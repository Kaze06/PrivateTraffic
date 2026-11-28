# PrivateTraffic

PrivateTraffic is Group 13's Software Engineering course project. The first release follows Task2/Task3: one permitted camera, 60-second vehicle counts and flow, observation time, explicit source state, calibrated road levels, and threshold alerts while the page is open.

Current milestone: integrated development baseline, including Y4M replay and count-evaluation tools. See [the acceptance record](docs/ACCEPTANCE.md) for prior replay evidence and remaining real-source checks.

## First run from GitHub

On Windows, the supported path is project-local and keeps Python packages out of the user's global Python installation:

```powershell
powershell -ExecutionPolicy Bypass -File tools/setup.ps1
powershell -ExecutionPolicy Bypass -File tools/start.ps1
```

The setup script creates `.venv` inside the repository, installs the API, video, PyTorch and RF-DETR runtime, and runs a fail-fast dependency check. The first model startup may download RF-DETR Nano weights into the model package cache. The start script then launches both the formal FastAPI service and the detector worker. Open http://127.0.0.1:8000/ and select a Pilot Camera.

On Windows with an NVIDIA GPU, `setup.ps1` first tries the tested CUDA 12.8 PyTorch profile. If the driver or hardware cannot use it, setup automatically installs the pinned CPU profile instead. On a CPU-only machine it installs the same CPU profile. RF-DETR also checks CUDA again at model startup and retries on CPU if CUDA initialization fails. To force the CPU profile on a GPU machine, run `powershell -ExecutionPolicy Bypass -File tools/setup.ps1 -CpuOnly`.

The setup and start scripts must be run from the repository checkout. They always use `.venv\Scripts\python.exe`, keep model files under `artifacts\runtime\model-cache`, and fail instead of silently using a global Python installation. Do not start a second API or detector worker manually while the formal service is running.

When a source has no authoritative capture timestamp, Detection view can still show display-only RF-DETR boxes, while the system withholds live counts and alerts. Visual inference can be inspected without promoting receipt time to a false measurement time.

Stop the formal application with:

```powershell
powershell -ExecutionPolicy Bypass -File tools/stop.ps1
```

Do not use `tools/demo_server.py` for the formal demonstration. It is a synthetic test harness with a separate database and is documented below only for software regression checks.

## Run the dashboard manually

Use Python 3.10 or newer. Prefer the setup script above. For a manual install, install the public dependencies and then choose exactly one inference profile:

```powershell
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m pip install -r requirements-gpu-cu128.txt  # NVIDIA/CUDA 12.8
# or: .venv/Scripts/python -m pip install -r requirements-cpu.txt
.venv/Scripts/python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. The API serves the dashboard; the detector is a separate process. The database is updated additively on startup. Existing records are not deleted.

The backend can be tested without downloading model weights, but the formal `Detection view` requires the full runtime installed by `tools/setup.ps1`. RF-DETR is pinned to 1.12.1. Source access, actual model inference and hardware throughput must still be checked on the selected pilot.

## Run the detector

Start the API first. For a permitted recording with a known original start time:

```powershell
python run_detector_worker.py --source clip.mp4 --recording-time "2020-01-01T00:00:00+08:00"
```

The worker registers replay metadata with the selected pilot camera before processing, and uploads a copy of a local clip. For a permitted remote HTTP(S) recording, also pass `--replay`. Purging replay files restores the original source URL. Set `API_BASE_URL` if the API is not at http://127.0.0.1:8000.

For live input, use `--timestamp-adapter module:function`. The callable receives `(stream_url, frame_index, media_position_ms)` and returns the authoritative timezone-aware source observation time, or `None` when unavailable. The four configured MnDOT playlists were checked on 2026-11-15 and contain no absolute PDT anchor; their verified live timing remains unavailable. OpenCV receipt time alone does not establish capture time; without that evidence the worker reports unavailable measurements. The worker may show the raw source while correctly withholding trusted live counts until an authoritative timestamp path is configured.

For an allowed **media playlist** whose provider confirms that each segment's PROGRAM-DATE-TIME is the first displayed video's observation time, use:

```powershell
python run_detector_worker.py --source "https://provider.example/media.m3u8" --hls-pdt --trust-hls-source-clock
```

This opt-in path decodes each exact segment with PyAV and derives frame UTC from its presentation timestamps. It supports unencrypted, independent, video-only MPEG-TS segments, each with an explicit timezone-aware PDT. Master playlists, audio tracks, encryption, byte ranges and initialization segments are unsupported and yield unavailable measurements. The trust flag records the operator's assertion; obtain the source timing evidence before enabling it. See [source timing and probe evidence](docs/SOURCE_TIMING.md).

## Inspect software behavior without a live feed

```powershell
.venv/Scripts/python tools/demo_server.py
```

Open http://127.0.0.1:8765/demo for controls and http://127.0.0.1:8765 for the dashboard. This separate local entry point uses `demo-session.db` and a camera named **SYNTHETIC TEST - not live traffic**. Enable a threshold of 25 on the dashboard, send low (20), then high (30). Repeating high should not produce another event; low re-arms it. The controls also inject stale/offline and replay states while preserving stored observation timestamps. Automatic aging is checked separately by the API tests. This is software validation, not a source permission, model-accuracy or live-latency result.

Stop a foreground demo with Ctrl+C. For the background demonstration on Windows, run `powershell -File tools/stop-demo.ps1`; it checks the process on port 8765 before stopping it.

The older `python seed_mock_data.py` command now creates only labelled non-live history in `demo-history.db` by default. It does not relabel real cameras as live or enable rules.

## Data and acceptance rules

- The RF-DETR worker counts distinct vehicle tracks seen within each 60-second source-time window, not line crossings. The separate [Y4M bridge](python_code/README.md) can generate line-crossing measurements for non-live replay; do not compare the two as though they used the same counting rule.
- The dashboard retains the measurement branch's default tracker. To compare the candidate adaptive tracker on the same permitted recording and window, run `python python_code/recording_auto_counts.py` with the same inputs twice, adding `--adaptive-tracking` on the second run and using a separate `--reports-out` path. This flag does not change live or dashboard behavior.
- Use source observation time, not upload or processing time. Missing/old/non-increasing live timestamps cannot become current measurements.
- Failed inference is invalid data, not zero traffic. Replay has an explicit recording time and cannot generate live alerts.
- A road remains `unable_to_determine` until calibration evidence and T1/T2 have been recorded. User alert thresholds are separate from road classification.
- C8351 starts with provisional T1=33 and T2=142 in newly seeded databases. Existing values are unchanged on startup; back up the database before explicitly updating it with `python_code/apply_camera_calibration.py`.
- A first valid alert observation sets the baseline. Only a below-to-at/above crossing creates an event; sustained high is suppressed.
- Source permission and retention evidence must be supplied before a live pilot. Uploaded permitted replay files are retained separately and can be purged. GPS and identity analysis are excluded.
- Prior evaluation targets are <=10% normal / <=15% peak count error, live freshness <=60 seconds and visible eligible alert <=30 seconds. Keep prior recording results tied to the tracker and windows that produced them; assess live performance separately.

See [shared contract](docs/CONTRACT.md) and [task record](docs/TASKS.md). Historical charts, notifications after page close and simultaneous camera monitoring are deferred.

## Tests

```powershell
.venv/Scripts/python -m pytest -q
```

The default run covers both `tests` and `python_code/tests`, including MP4 transcoding for Y4M replay. Install the root `requirements.txt` first; tests do not require RF-DETR weights.

With Playwright and its Chromium browser installed, run `node tools/check-browser.cjs` while the demo is running. `PLAYWRIGHT_MODULE` can point to an existing Playwright installation.

Behavior checks use isolated SQLite databases. Browser screenshots and test evidence are stored in `artifacts/`; synthetic scenarios are labelled.

## Team

- Zian Song 1240008286 (leader): integration and acceptance coordination
- Jiajun Chen 1240000551: source and failure-state acceptance
- Ziyan Yao 1230020566: measurement and calibration acceptance
