# Integration and review evidence

## Measurement and tracking integration (2026-11-23)

The integration retains the measurement branch's default tracker and source-time worker. The offline evaluator exposes the adaptive tracker for same-recording comparison. Default `python -m pytest -q` now covers both test directories: 148 passed, 13 dependency deprecation warnings. The new regression covers single-frame suppression, reacquisition after a missed frame, small-box rejection and counting the same visible track in separate windows. The original labeled recordings were unavailable in this checkout, so no comparative accuracy result was obtained and the dashboard default was not switched.

## Candidate

The reviewed integration/first-release candidate has been consolidated into main. Compare with 14eacad05dd10515b3e05f8407e843258d652889. The user subsequently authorized main consolidation and publication of the checked stage baseline to origin/main. Functional candidate through fc840dc; subsequent delivery commit adds documentation and demonstration evidence.

## Independent review

The gpt-6.1-sol reviewer inspected the actual integration candidate and reproduced defects through the real routes. Resolved findings:

- Demo configuration could inherit the production database/upload directory; its own paths are now forced.
- Demo stale injection rewrote observation timestamps; it now changes source state only.
- Normal 60-second source cadence plus receipt delay erased alert baselines; continuity now uses source windows and survives monitor-persisted stale state. Nine focused regressions confirmed continuity, real interruption and replay registration.
- CLI recording metadata did not reach the API; replay configuration now registers before processing.
- Purging an active CLI replay could be undone by a late worker report; retired replay reports now receive 409 and the fixed-source reader stops. Five focused review tests passed, including restored custom URL and cleared recording time. No additional actionable defect was found in that focused review.

## Software evidence

On 2026-11-15, the final integrated candidate passed `python -m pytest -q`: **74 passed, 0 failed**, with 9 Starlette/httpx TestClient deprecation warnings. The environment used the existing progress-review-20261115 virtual environment.

A historical browser scenario check passed against the local alert routes and WebSocket. Its temporary browser script and screenshots are no longer part of the repository; current verification uses the formal API/worker entry points and isolated regression tests.


That historical check used an isolated SQLite database and synthetic measurement inputs. It did not run RF-DETR, show an actual permitted recording, or establish source timing, count accuracy or real latency.

## Merge decision and next work

The reviewed local software candidate is ready for team inspection. Consolidation into main records the software development baseline; full first-release acceptance remains pending. The source permission/timestamp path, permitted samples, real inference and manual count comparison, road calibration and user acceptance remain open in ACCEPTANCE.md. Main consolidation and publication are authorized as a stage baseline; external acceptance gates remain open.

The next timestamp software block is now implemented as opt-in segment-aligned HLS decoding; source-specific activation still needs authoritative metadata and source permission. It translates per-frame source metadata into UTC capture time; receipt time cannot substitute for it. In parallel, the source owner supplies permitted recordings with original start times and the measurement owner prepares manual 60-second normal/peak counts.

## Source timestamp increment

Candidate af99e3f adds `backend/app/hls_timestamp.py`, integrates the worker reader, and adds 17 focused tests. Full suite after installing pinned PyAV 16.1.0: **91 passed, 0 failed, 9 existing TestClient deprecation warnings**. Tests encode/decode actual synthetic MPEG-TS with reordered frames and verify source UTC/frame identity; no real traffic video was downloaded. Independent gpt-6.1-sol review reran all 17 HLS tests and found no actionable defect.

Metadata-only public probe of C631, C825, C1628 and C8351 returned HTTP 200 but no PROGRAM-DATE-TIME in any selected media playlist. This leaves selected-source live timing acceptance open; permission and the provider's clock semantics are still required. See SOURCE_TIMING.md for supported inputs and the exact source evidence.

This increment changes no frontend files. Prior browser layout/alert evidence is historical. HLS-specific source results are established by the decoder/worker tests; no synthetic server is part of the current formal runtime.

## Main publication check (2026-11-15)

Fetched origin before publication: origin/main was 19f37f0. Consolidated main 7692ee8 retains that history and all commits from origin/feature/rfdetr-core-pipeline-and-alerts. Relative to reviewed ef5a49b, consolidation changes only documentation. A fresh test run in the main checkout passed **91 tests**, with the same 9 dependency deprecation warnings. Existing frontend/browser evidence applies to the unchanged implementation. Publication uses a normal fast-forward push, preserving remote history. This milestone is the software development baseline described in README.md; the real-source acceptance record remains open.
