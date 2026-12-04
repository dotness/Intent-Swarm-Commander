# Tasks: After-Action Review & Mission Replay UI

**Input**: Design documents from `/specs/013-aar-replay-ui/`

**Prerequisites**: `plan.md`, `spec.md`, `research.md`, `data-model.md`, `contracts/aar-replay-contract.md`, `quickstart.md`

**Tests**: Included as required by `FR-018`, `SC-001`–`SC-007`, Security Design & Verification Plan, and `quickstart.md`.

**Organization**: Tasks are grouped by user story to enable independent implementation and testing of each story.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: Which user story this task belongs to (`US1`, `US2`, `US3`, `US4`)
- Exact file paths are included in every task description.

## Path Conventions

- **Central C2 microservice (`uservice-template` DDD)**: `src/uservice/`
- **Operator web dashboard**: `src/dashboard/`
- **CLI / operational scripts**: `scripts/`
- **Runtime orchestration**: `docker-compose.yml`
- **Automated tests**: `tests/unit/`, `tests/contract/`, `tests/e2e/`

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Initialize storage package scaffolding, local Ed25519 key generation tooling, and container environment pass-through variables with zero new third-party packages.

- [X] T001 Initialize `src/uservice/analytics/models/storage/__init__.py` package and confirm required dependencies (`duckdb`, `pyarrow`, `cryptography`, `boto3`, `sqlalchemy[asyncio]`, `fastapi`, `pydantic`, Playwright) are present in pyproject.toml with zero new third-party packages added
- [X] T002 [P] Create local dev/CI Ed25519 audit signing keypair generator CLI (writes PEM private/public keys and SHA-256 key ID to caller-specified directory without committing secrets) in scripts/generate_aar_signing_key.py
- [X] T003 [P] Add `AAR_SIGNING_PRIVATE_KEY_PATH`, `AAR_SIGNING_PRIVATE_KEY_PEM`, `AAR_SIGNING_KEY_ID`, `AAR_EXPORT_MAX_WINDOW_HOURS`, `AAR_EXPORT_MAX_BYTES`, and `AAR_EXPORT_MAX_SNAPSHOTS` environment pass-through variables to the `backend` service in docker-compose.yml

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Core schemas, dual-timestamp telemetry compaction, PostgreSQL transactional outbox ORM table, audit enum migration, and Pydantic v2 analytics contracts required across all user stories.

**⚠️ CRITICAL**: No user story work can begin until this phase is complete.

- [X] T004 [P] Add optional UTC `ingested_at: datetime | None` field to `SwarmTelemetryEvent` in src/uservice/telemetry/models/contract/events.py and stamp `ingested_at = datetime.now(timezone.utc)` during MQTT message ingest in src/uservice/telemetry/operations/ingestor.py
- [X] T005 Extend telemetry PyArrow schema, `_event_to_row()`, `write_parquet_bytes()`, and `read_parquet_bytes()` to persist `ingested_at` (`timestamp[us, tz=UTC]`) alongside source `timestamp` in src/uservice/telemetry/operations/compactor.py (depends on T004)
- [X] T006 [P] Define `AnalyticsEventOutbox` SQLAlchemy ORM model (`analytics_event_outbox` table with `event_id` unique index, `project_id`/`swarm_id`/`drone_id`/`category`/`source_ts`/`archived_at` indexes, causal IDs, `payload_json`, `retry_count`, `last_error`) in src/uservice/analytics/models/storage/outbox.py (depends on T001)
- [X] T007 [P] Add `AuditEventType.AAR_BUNDLE_EXPORTED = "aar_bundle_exported"` to `AuditEventType` in src/uservice/operation/audit.py
- [X] T008 Register `src.uservice.analytics.models.storage.outbox` in `init_db()` and add idempotent PostgreSQL DDL `ALTER TYPE auditeventtype ADD VALUE IF NOT EXISTS 'AAR_BUNDLE_EXPORTED'` in src/uservice/database/engine.py (depends on T006, T007)
- [X] T009 Extend Pydantic v2 contracts in src/uservice/analytics/models/contract/aar.py with `AarQueryType` (`summary | trajectory | battery_decay | detections | track | timeline | windows`), validated `bucket_seconds` allow-list (`{1, 2, 5, 10, 30, 60}`), `categories`, `skew_threshold_s`, `gap_seconds`, `ArchivalStatusResponse`, `CorridorReplayOverlayRecord`, `CorridorReplayOverlayResponse`, `AarBundleExportRequest`, `BundleManifest`, and `BundleVerificationResult`

**Checkpoint**: Foundation ready — user story implementation can now begin in priority order or parallel by story.

---

## Phase 3: User Story 1 - Historical Flight Track Playback & Timeline Scrubbing (Priority: P1) 🎯 MVP

**Goal**: Enable operators to switch the tactical dashboard into a live-isolated Replay view, auto-discover historical activity windows (with one-click "Latest Activity" jump) or choose custom start/end ranges, play back smooth 1 Hz interpolated drone tracks at 0.5x–8x speeds with signal-gap handling and bounded lookahead prefetching, and surface incoming live HITL requests via a non-blocking banner with one-click Live switch.

**Independent Test**: Run `.venv/bin/pytest tests/unit/test_aar_replay_queries.py tests/contract/test_aar_replay_contract.py -k "track or windows or us1" -v` and exercise Replay mode in the dashboard against archived flight telemetry to verify interpolated map playback, scrubber responsiveness, multi-window prefetching, zero live telemetry map overwrites, and the non-blocking live HITL alert banner.

### Tests for User Story 1

> **NOTE: Write these tests FIRST, ensure they FAIL before implementation**

- [X] T010 [P] [US1] Write hermetic unit tests for DuckDB MinIO partition pruning (`dt=` ±1d, `/swarm=`, strict telemetry vs. `events/` prefix isolation), legacy Parquet `COALESCE(ingested_at, timestamp)` reading with `union_by_name=true`, `track` `time_bucket` (`arg_max` representative telemetry, invalid `bucket_seconds` rejection), `limit + 1` pagination metadata (`has_more`, `next_from_ts`), `windows` `LAG()` activity sessionization (`gap_seconds`), and a synthetic 30-minute × 5-drone benchmark asserting `execution_ms < 2000` (`SC-001`) in tests/unit/test_aar_replay_queries.py
- [X] T011 [P] [US1] Write hermetic HTTP contract and security tests for `GET/POST /api/v1/analytics/aar` (`query_type=track` and `windows`), `401`/`403` `analytics:read` RBAC, `422` validation (`bucket_seconds`, `from_ts > to_ts`), `project_id` isolation, and fail-closed `500` on MinIO outage (bound strictly to `127.0.0.1`) in tests/contract/test_aar_replay_contract.py

### Implementation for User Story 1

- [X] T012 [US1] Implement MinIO key partition pruning, telemetry/events prefix isolation, `read_parquet(?, union_by_name=true)`, parameterized `track` (`time_bucket` via constant interval mapping + `arg_max`) with `has_more`/`next_from_ts` pagination, and `windows` sessionization in src/uservice/analytics/operations/duckdb_runner.py (depends on T005, T009)
- [X] T013 [US1] Update `AnalyticsFacade.run_aar()` in src/uservice/analytics/facade/analytics.py and `GET/POST /api/v1/analytics/aar` in src/uservice/analytics/api/routes.py to accept `bucket_seconds`, `categories`, `skew_threshold_s`, and `gap_seconds`, validate `from_ts <= to_ts` (`422`), and populate pagination `meta` (`has_more`, `next_from_ts`, `window_start_ts`, `window_end_ts`) (depends on T012)
- [X] T014 [P] [US1] Add `fetchAarReplay()` and `fetchAarWindows()` authenticated API helpers in src/dashboard/js/api.js
- [X] T015 [P] [US1] Extend `MapController` with dedicated `replayTrackLayerGroup`, `renderReplayTracks(droneStates)` (including dashed stale/signal-gap rendering for `> 10 s` gaps), and `clearReplayLayers()` using strictly XSS-safe DOM construction in src/dashboard/js/map.js
- [X] T016 [P] [US1] Add Live/Replay mode switcher, `#replay-mode-banner`, non-blocking `#replay-live-hitl-banner` (`"Switch to Live & Review"`), Replay window selector + `"Latest Activity"` jump + manual start/end pickers + swarm/drone filters, timeline scrubber/play/pause/step/speed (`0.5x`–`8x`) controls, and CSS styles in src/dashboard/index.html and src/dashboard/css/style.css
- [X] T017 [US1] Create `window.ReplayController` core in src/dashboard/js/replay.js with `enterReplay()`/`exitReplay()`/`isActive()`, `loadWindows()`/`jumpToLatestWindow()`, bounded LRU 10-minute window cache (max 6 windows, 65% lookahead prefetch, `next_from_ts` splitting), `requestAnimationFrame` interpolation (linear position/altitude/battery + shortest-arc heading + `> 10 s` signal-gap hold), scrubber/speed controls, and non-blocking live HITL alert banner (zero `innerHTML`/`alert()`/`confirm()`) (depends on T014, T015, T016)
- [X] T018 [US1] Wire Replay mode isolation into src/dashboard/js/main.js so `pollTelemetry()` and `refreshTacticalOverlays()` skip live map overwrites while `ReplayController.isActive()` is true (`SC-007`), `pollHitl()` routes pending live approvals to `ReplayController.showLiveHitlAlert()` (`Clarify Q2`), and exiting Replay or clicking `"Switch to Live & Review"` restores live map state immediately (depends on T017)
- [X] T019 [US1] Run `.venv/bin/pytest tests/unit/test_aar_replay_queries.py tests/contract/test_aar_replay_contract.py -k "track or windows or us1" -v` and confirm US1 tests pass in tests/unit/test_aar_replay_queries.py and tests/contract/test_aar_replay_contract.py

**Checkpoint**: User Story 1 (MVP) is independently functional and testable — operators can discover windows, scrub/play interpolated tracks, pause live map overwrites, and respond to non-blocking live HITL banners.

---

## Phase 4: User Story 2 - Unified Detection, Snapshot, Target Lineage & HITL Governance Timeline (Priority: P1)

**Goal**: Reliably archive HITL governance lifecycle events into MinIO `events/` Parquet via the PostgreSQL outbox compactor (`<= 15 s` nominal freshness, zero silent loss), merge detections and HITL events on the Replay timeline (`ORDER BY source_ts ASC, ingest_ts ASC`), and synchronize map/timeline detection markers to archived snapshots, target lineage history, and HITL operator provenance.

**Independent Test**: Run `.venv/bin/pytest tests/unit/test_unified_event_outbox.py tests/unit/test_aar_replay_queries.py tests/contract/test_aar_replay_contract.py -k "outbox or timeline or hitl or archival" -v` and verify Replay renders synchronized detection markers opening snapshots + target lineage alongside HITL decision operator IDs and rationales.

### Tests for User Story 2

> **NOTE: Write these tests FIRST, ensure they FAIL before implementation**

- [X] T020 [P] [US2] Write hermetic unit tests for `enqueue_outbox_event()`, `HitlFacade.record_timeout()` (`hitl_timed_out` emission + `timeout_triggered=True`), `UnifiedEventCompactor.flush()` (Hive-partitioned `events/` Parquet output, `archived_at` set only post-MinIO `put_object`), retry durability across MinIO outages (`retry_count`, `last_error`, 0% silent drop), and `stalled` health status (`SC-003`) in tests/unit/test_unified_event_outbox.py
- [X] T021 [P] [US2] Add unit tests for DuckDB `timeline` `UNION ALL` (merging telemetry detections and `edge_autonomous` alerts with `events/` HITL records while excluding corridor telemetry alerts and deduplicating `event_id` preferring `unified_events`), `lat`/`lon`/`alt_m` projection, deterministic `ORDER BY source_ts ASC, ingest_ts ASC, event_id ASC`, `skew_s` / `clock_skew_flagged` (`> 2.0 s`), DDIL `replayed=true` ordering, and category filters in tests/unit/test_aar_replay_queries.py
- [X] T022 [P] [US2] Add contract tests for `query_type=timeline` (`target_id` and `snapshot_proxy_url` enrichment) and `GET /api/v1/analytics/archival/status` (`analytics:read` RBAC + stall status schema) in tests/contract/test_aar_replay_contract.py

### Implementation for User Story 2

- [X] T023 [US2] Implement `enqueue_outbox_event()`, `write_events_parquet_bytes()`, and `UnifiedEventCompactor` (5–15s micro-batching to MinIO `projects/{project_id}/events/dt={YYYY-MM-DD}/swarm={swarm_id}/...`, retry retention on failure, stall tracking & structured error logging) in src/uservice/analytics/operations/event_compactor.py (depends on T006)
- [X] T024 [US2] Wire `UnifiedEventCompactor` startup/shutdown (`app.state.event_compactor`) and detection-triggered `hitl_requested` outbox insertion in src/uservice/main.py, and wire `hitl_requested`, `hitl_approved`, `hitl_rejected` outbox rows plus an explicit `HitlFacade.record_timeout()` method (`timeout_triggered=True`, `status="decided"`, `event_type="hitl_timed_out"` in `analytics_event_outbox`) in src/uservice/hitl/facade/hitl.py (depends on T023)
- [X] T025 [US2] Implement DuckDB `timeline` `UNION ALL` query (reading detections and `edge_autonomous` alerts with `lat`/`lon`/`alt_m` from `telemetry`, reading corridor/C2/HITL rows from `unified_events` with deterministic `event_id` deduplication, computing `skew_s`/`clock_skew_flagged`, and applying category filters) in src/uservice/analytics/operations/duckdb_runner.py, wire `get_archival_status()` + `ThreatFacade` `target_id` enrichment + `meta.archival_stalled` in src/uservice/analytics/facade/analytics.py, and expose `GET /api/v1/analytics/archival/status` in src/uservice/analytics/api/routes.py (depends on T013, T023)
- [X] T026 [P] [US2] Add `fetchArchivalStatus()` in src/dashboard/js/api.js, and extend `MapController` with `renderReplayDetections(detections, onSelect)` and `openTargetLineageModal(targetId, onReviewed, { highlightEventId, cursorTs })` (highlighting selected detection and badging `detected_at > cursorTs` as `Post-cursor`) in src/dashboard/js/map.js
- [X] T027 [US2] Extend src/dashboard/js/replay.js and src/dashboard/index.html to load `timeline` events per cached window, render synchronized detection & HITL markers on timeline and map, open archived detection snapshots (`fetchSnapshotBlobUrl()` with tracked `URL.revokeObjectURL()`) and target lineage modal, inspect HITL lifecycle status/operator ID/rationale/causal links, support Prev/Next event stepping, and toggle Detections & HITL layers independently without resetting cursor (depends on T017, T026)
- [X] T028 [US2] Run `.venv/bin/pytest tests/unit/test_unified_event_outbox.py tests/unit/test_aar_replay_queries.py tests/contract/test_aar_replay_contract.py -k "outbox or timeline or hitl or archival" -v` and confirm US2 tests pass in tests/unit/test_unified_event_outbox.py, tests/unit/test_aar_replay_queries.py, and tests/contract/test_aar_replay_contract.py

**Checkpoint**: User Stories 1 AND 2 work seamlessly together — flight tracks, target detections, archived snapshots, target lineage, and HITL governance accountability appear synchronized on one timeline.

---

## Phase 5: User Story 3 - Orders, Commands, Safety Gate Verdicts & Corridor Survey Overlays (Priority: P2)

**Goal**: Archive SMEAC orders, dispatched swarm commands, safety/threat-gate verdicts, and corridor survey milestones into the unified timeline; expose `GET /api/v1/analytics/replay/corridors`; surface causal links, dual `source_ts`/`ingest_ts` clock-skew flags, and synchronized 3D corridor overlays across all 5 independently toggleable replay layers.

**Independent Test**: Run `.venv/bin/pytest tests/unit/test_unified_event_outbox.py tests/unit/test_aar_replay_queries.py tests/contract/test_aar_replay_contract.py -k "order or verdict or corridor or us3" -v` and verify causal links (order → command → verdict → HITL), dual-timestamp clock-skew flags, synchronized 3D corridor SVGs/filmstrip, and all 5 layer toggles.

### Tests for User Story 3

> **NOTE: Write these tests FIRST, ensure they FAIL before implementation**

- [X] T029 [P] [US3] Add unit tests verifying outbox emission for `smeac_submitted`, `command_generated`, `command_dispatched`, `safety_verdict` (passed/warned/blocked/threat_conflict plus optional Feature #2 `ruleset_hash`/`ir_hash`/`proof_ref` fields), and `corridor_phase`/`corridor_override`/`corridor_report` in tests/unit/test_unified_event_outbox.py
- [X] T030 [P] [US3] Add contract tests for `GET /api/v1/analytics/replay/corridors` and `GET /api/v1/analytics/replay/corridors/{survey_id}/snapshots/{snapshot_id}` (`analytics:read` RBAC, `project_id` isolation, optional `swarm_id`/`from_ts`/`to_ts`, `analytics:read`-authorized BFF `image_proxy_url`, `nosniff`/`no-store` headers, `404` cross-project/missing snapshot, and coordinate-free null `origin_pose` handling) in tests/contract/test_aar_replay_contract.py

### Implementation for User Story 3

- [X] T031 [P] [US3] Emit `smeac_submitted`, `command_generated`, and threat-gate `safety_verdict` outbox rows inside `SmeacFacade.submit_smeac_order()` in src/uservice/smeac/facade/smeac.py, and emit `safety_verdict` (`safety_check_activity`) and `command_dispatched` (`dispatch_edge_mission_activity`) outbox rows in src/uservice/smeac/operations/process.py (depends on T023)
- [X] T032 [P] [US3] Emit `corridor_phase`, `corridor_override`, and `corridor_report` outbox rows inside existing DB transactions in src/uservice/corridor/operations/survey_service.py and add `list_replay_overlays()` plus `get_snapshot_image_for_replay()` (accepting `analytics:read` or `swarm:read`, enforcing `project_id` + `survey_id` ownership, and populating `image_proxy_url` with `/api/v1/analytics/replay/corridors/{survey_id}/snapshots/{snapshot_id}?project_id=...`) in src/uservice/corridor/facade/corridor.py (depends on T023)
- [X] T033 [US3] Implement `AnalyticsFacade.get_corridor_replay_overlays()` and `get_corridor_snapshot_image()` delegating strictly through `CorridorFacade` in src/uservice/analytics/facade/analytics.py and expose `GET /api/v1/analytics/replay/corridors` and `GET /api/v1/analytics/replay/corridors/{survey_id}/snapshots/{snapshot_id}` in src/uservice/analytics/api/routes.py (depends on T032)
- [X] T034 [P] [US3] Add `fetchReplayCorridors()` in src/dashboard/js/api.js, add `renderReplayCorridor(surveys, cursorMs)` (projecting relative ENU breadcrumbs onto Leaflet only when `origin_pose` carries valid WGS84 `lat`/`lon`) in src/dashboard/js/map.js, and expose `renderReplayState(surveys, cursorMs)` reusing XSS-safe 3D plan, elevation profile SVG, findings, unexplored branches, and snapshot filmstrip renderers in src/dashboard/js/corridor.js
- [X] T035 [US3] Extend src/dashboard/js/replay.js and src/dashboard/index.html with all 5 independent layer toggles (`tracks`, `detections`, `hitl`, `c2`, `corridor`), causal order/command/verdict/HITL links, dual-timestamp (`source_ts` + `ingest_ts` + clock-skew & DDIL `replayed` badges) event inspector, archival-stall warning badge, and synchronized corridor overlay rendering (depends on T027, T033, T034)
- [X] T036 [US3] Run `.venv/bin/pytest tests/unit/test_unified_event_outbox.py tests/unit/test_aar_replay_queries.py tests/contract/test_aar_replay_contract.py -k "order or verdict or corridor or us3" -v` and confirm US3 tests pass in tests/unit/test_unified_event_outbox.py and tests/contract/test_aar_replay_contract.py

**Checkpoint**: User Stories 1, 2, AND 3 work together — complete C2 causal chains, clock-skew visibility, and 3D corridor overlays are inspectable across all 5 replay layers.

---

## Phase 6: User Story 4 - Tamper-Evident Signed Mission Bundle Export & Offline Verification (Priority: P2)

**Goal**: Enable authorized operators to export a self-contained Ed25519/SHA-256 signed Mission Audit Bundle of canonical raw flight tracks, unified timeline events, corridor overlays, and verified MinIO snapshots within configurable size/window limits (`Clarify Q3` & `Q4`, fail-closed on missing key/evidence), and verify exported bundles completely offline via `scripts/verify_audit_bundle.py` using an out-of-band trusted public key.

**Independent Test**: Run `.venv/bin/pytest tests/unit/test_aar_bundle_export_and_verify.py tests/contract/test_aar_replay_contract.py -k "export or verify or bundle or us4" -v` and verify `scripts/verify_audit_bundle.py` passes (exit `0`) on unmodified bundles and fails (exit `1` naming the compromised path) when any entry is modified, deleted, or injected.

### Tests for User Story 4

> **NOTE: Write these tests FIRST, ensure they FAIL before implementation**

- [X] T037 [P] [US4] Write hermetic unit tests for `MissionBundleExporter` and `verify_audit_bundle()` verifying canonical raw tracks (no downsampled duplicate per Clarify Q4), SHA-256 manifest + Ed25519 signature pass, out-of-band public key enforcement (rejecting embedded/wrong/missing key per Clarify Q3), tamper detection (modified event/track/snapshot/manifest, deleted file, extra unlisted file), zip-slip/symlink/duplicate/bomb rejection, configurable export ceiling (`422`), and fail-closed missing signing key (`503`) or missing snapshot (`404`) in tests/unit/test_aar_bundle_export_and_verify.py
- [X] T038 [P] [US4] Add HTTP contract and subprocess CLI tests for `POST /api/v1/analytics/aar/export` (`analytics:read` RBAC, `project_id` isolation, `Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, `Cache-Control: private, no-store`, `X-Bundle-Id`, `X-Bundle-Key-Id`, `AuditEventType.AAR_BUNDLE_EXPORTED` logging, `404`/`422`/`503` responses) and `scripts/verify_audit_bundle.py` exit codes (`0`/`1`/`2`) + `--json` payload in tests/contract/test_aar_replay_contract.py

### Implementation for User Story 4

- [X] T039 [P] [US4] Implement zero-network pure offline verification core `verify_audit_bundle()` (`BundleVerificationResult`, zip-slip/symlink/duplicate/size hardening, mandatory out-of-band Ed25519 PEM public key verification, exact member set equality, SHA-256 verification) in src/uservice/analytics/operations/bundle_verifier.py (depends on T009)
- [X] T040 [US4] Implement standalone offline verifier CLI (`--bundle`, `--public-key`, `--json`, exit codes `0`/`1`/`2`) wrapping `verify_audit_bundle()` in scripts/verify_audit_bundle.py (depends on T039)
- [X] T041 [US4] Add `export_window_records()` in src/uservice/analytics/operations/duckdb_runner.py and implement `MissionBundleExporter` (`SigningKeyUnavailableError`, `BundleLimitExceededError`, `SnapshotEvidenceMissingError`, fail-closed Ed25519 signing key loading from `AAR_SIGNING_PRIVATE_KEY_PATH`/`AAR_SIGNING_PRIVATE_KEY_PEM`, `AAR_EXPORT_MAX_WINDOW_HOURS`/`AAR_EXPORT_MAX_BYTES`/`AAR_EXPORT_MAX_SNAPSHOTS` guardrails, fail-closed MinIO snapshot fetching, canonical `manifest.json` + `manifest.sig` `.zip` packaging) in src/uservice/analytics/operations/bundle_exporter.py (depends on T025)
- [X] T042 [US4] Implement `AnalyticsFacade.export_mission_bundle()` (`analytics:read`, `project_id` scoping, `CorridorFacade` overlay inclusion, `AuditEventType.AAR_BUNDLE_EXPORTED` audit persistence) in src/uservice/analytics/facade/analytics.py and expose `POST /api/v1/analytics/aar/export` with hardened download headers and `404`/`422`/`503` HTTP mappings in src/uservice/analytics/api/routes.py (depends on T007, T033, T041)
- [X] T043 [P] [US4] Add `exportAarBundle()` binary download helper in src/dashboard/js/api.js and wire `"Export Signed Bundle"` button with non-blocking error banner and `URL.revokeObjectURL()` cleanup in src/dashboard/js/replay.js and src/dashboard/index.html (depends on T035)
- [X] T044 [US4] Run `.venv/bin/pytest tests/unit/test_aar_bundle_export_and_verify.py tests/contract/test_aar_replay_contract.py -k "export or verify or bundle or us4" -v` and confirm US4 unit, contract, and CLI tests pass in tests/unit/test_aar_bundle_export_and_verify.py and tests/contract/test_aar_replay_contract.py

**Checkpoint**: All 4 user stories are complete and independently verified — full tamper-evident mission audit bundle export and zero-network offline verification are operational.

---

## Phase 7: Polish, E2E Verification, Security & Architecture Review

**Purpose**: End-to-end Playwright + CLI verification, static security and Constitution VI/VII checks, mandatory `uservice-arch-reviewer` review gate, and full regression validation.

- [X] T045 Create live zero-mock Playwright E2E test exercising fly-and-detect + HITL decision → opening Replay → auto-discovered latest window → scrubbing to detection timestamp (asserting `< 250 ms` scrub update latency per `SC-002`) → verifying interpolated track, detection marker, archived snapshot, target lineage modal, HITL entry with operator ID/rationale, non-blocking live HITL banner (`FR-002`), downloading signed mission bundle, and invoking `scripts/verify_audit_bundle.py` (unmodified pass + tampered fail) in tests/e2e/prod_aar_replay.spec.js
- [X] T046 [P] Execute static security & Constitution VI/VII verification checks (zero `ImportError`/`*_AVAILABLE` in `src/`, zero `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`alert()`/`confirm()`/`prompt()` in `src/dashboard/js/replay.js` and modified dashboard scripts, parameterized DuckDB SQL check, and `.venv/bin/ruff check src/ tests/ scripts/`) across src/, scripts/, and tests/
- [X] T047 Invoke `.agents/agents/uservice-arch-reviewer` against all new/modified modules in `src/uservice/analytics/`, `src/uservice/smeac/`, `src/uservice/hitl/`, `src/uservice/corridor/`, `src/uservice/telemetry/`, `src/dashboard/`, and `scripts/` and resolve any DDD layering, RBAC/IDOR, or single-path findings documented in specs/013-aar-replay-ui/plan.md
- [X] T048 Run full hermetic regression suite (`.venv/bin/pytest tests/unit/ tests/contract/ -v`) and verify Steps 1, 2, and 4 in specs/013-aar-replay-ui/quickstart.md end-to-end
- [X] T049 Run live Docker Compose + Playwright validation (`docker compose up -d --build && npx playwright test tests/e2e/prod_aar_replay.spec.js`) and record architecture review & verification notes in specs/013-aar-replay-ui/plan.md

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1: T001–T003)**: No dependencies — start immediately.
- **Foundational (Phase 2: T004–T009)**: Depends on Phase 1 (`T001`) — BLOCKS all user stories (`US1`–`US4`).
- **User Story 1 (Phase 3: T010–T019, P1 🎯 MVP)**: Depends on Phase 2 (`T005`, `T009`) — no dependencies on US2, US3, or US4.
- **User Story 2 (Phase 4: T020–T028, P1)**: Depends on Phase 2 (`T006`, `T008`, `T009`); extends DuckDB runner/API/UI built in `US1` (`T013`, `T017`).
- **User Story 3 (Phase 5: T029–T036, P2)**: Depends on `US2` outbox (`T023`) and Replay UI (`T027`) for timeline + 5-layer + corridor integration.
- **User Story 4 (Phase 6: T037–T044, P2)**: Pure verifier (`T039`, `T040`) can start immediately after Phase 2 (`T009`); full bundle export (`T041`, `T042`) integrates `US2`/`US3` timeline & corridor overlays (`T025`, `T033`).
- **Polish, E2E & Review (Phase 7: T045–T049)**: Depends on all desired user stories (`US1`–`US4`) being complete.

### Within Each User Story

- Tests marked `[P]` MUST be written first and observed failing before implementation.
- Storage / schema / outbox primitives before DuckDB query / compactor / exporter operations.
- Operations before Facade and FastAPI routes.
- API client & Map/Corridor extensions before `ReplayController` (`replay.js`) and `main.js` wiring.
- Story verification test run (`T019`, `T028`, `T036`, `T044`) closes each phase cleanly before advancing.

---

## Parallel Opportunities & Examples

### Phase 1 & Phase 2 Parallel Batch
```bash
# After T001 initializes storage package:
Task: "T002 [P] Create Ed25519 keygen script in scripts/generate_aar_signing_key.py"
Task: "T003 [P] Add AAR_* env vars to docker-compose.yml"
Task: "T004 [P] Add ingested_at to SwarmTelemetryEvent & TelemetryIngestor"
Task: "T006 [P] Define AnalyticsEventOutbox ORM model in src/uservice/analytics/models/storage/outbox.py"
Task: "T007 [P] Add AuditEventType.AAR_BUNDLE_EXPORTED in src/uservice/operation/audit.py"
```

### User Story 1 Parallel Example
```bash
# Tests in parallel:
Task: "T010 [P] [US1] DuckDB track & windows unit tests in tests/unit/test_aar_replay_queries.py"
Task: "T011 [P] [US1] AAR track & windows contract/RBAC tests in tests/contract/test_aar_replay_contract.py"

# Independent dashboard prep tasks in parallel while backend DuckDB track query (T012/T013) runs:
Task: "T014 [P] [US1] Add fetchAarReplay & fetchAarWindows in src/dashboard/js/api.js"
Task: "T015 [P] [US1] Add replayTrackLayerGroup & signal-gap markers in src/dashboard/js/map.js"
Task: "T016 [P] [US1] Add Replay mode switcher, banners, scrubber & CSS in src/dashboard/index.html & css/style.css"
```

### User Story 2 Parallel Example
```bash
# Tests in parallel:
Task: "T020 [P] [US2] Outbox durability & stall alerting unit tests in tests/unit/test_unified_event_outbox.py"
Task: "T021 [P] [US2] Timeline UNION ALL & clock-skew unit tests in tests/unit/test_aar_replay_queries.py"
Task: "T022 [P] [US2] Timeline & archival status contract tests in tests/contract/test_aar_replay_contract.py"
```

### User Story 3 Parallel Example
```bash
# Tests & C2 outbox emitters in parallel:
Task: "T029 [P] [US3] SMEAC/verdict/corridor outbox unit tests in tests/unit/test_unified_event_outbox.py"
Task: "T030 [P] [US3] Corridor replay overlay contract tests in tests/contract/test_aar_replay_contract.py"
Task: "T031 [P] [US3] Emit SMEAC/command/verdict outbox rows in smeac/facade/smeac.py & process.py"
Task: "T032 [P] [US3] Emit corridor outbox rows & overlay query in corridor/operations/survey_service.py & facade/corridor.py"
Task: "T034 [P] [US3] Dashboard corridor replay rendering in api.js, map.js & corridor.js"
```

### User Story 4 Parallel Example
```bash
# Tests + offline verifier core/CLI in parallel:
Task: "T037 [P] [US4] Exporter & verifier unit/tamper tests in tests/unit/test_aar_bundle_export_and_verify.py"
Task: "T038 [P] [US4] Export endpoint & CLI exit-code contract tests in tests/contract/test_aar_replay_contract.py"
Task: "T039 [P] [US4] Pure offline bundle verifier core in src/uservice/analytics/operations/bundle_verifier.py"
Task: "T043 [P] [US4] Bundle export download button & API helper in api.js, replay.js & index.html"
```

---

## Implementation Strategy

### MVP First (Phases 1–3: User Story 1 Only)
1. Complete **Phase 1: Setup** (`T001`–`T003`) and **Phase 2: Foundational** (`T004`–`T009`).
2. Complete **Phase 3: User Story 1** (`T010`–`T019`).
3. **STOP and VALIDATE**: Run US1 unit/contract tests (`T019`) and verify Replay mode track interpolation, window auto-discovery, live map isolation, and non-blocking live HITL banner in the dashboard.

### Incremental Delivery
1. **Setup + Foundational** (`T001`–`T009`) → Dual timestamps & transactional outbox schema ready.
2. **US1 (`T010`–`T019`)** → Track playback, scrubbing, window discovery, live HITL alert banner (MVP).
3. **US2 (`T020`–`T028`)** → Durable event archival (`<= 15 s`), detections, snapshots, target lineage, HITL governance timeline.
4. **US3 (`T029`–`T036`)** → SMEAC orders, commands, safety verdicts, clock-skew inspector, 3D corridor overlays, 5 layer toggles.
5. **US4 (`T037`–`T044`)** → Ed25519/SHA-256 signed Mission Audit Bundle export + zero-network offline CLI verifier.
6. **Phase 7 (`T045`–`T049`)** → Live Playwright E2E + CLI tamper test, security checks, `.agents/agents/uservice-arch-reviewer` review gate, full regression.

### Parallel Team Strategy
Once **Phase 2** (`T009`) finishes:
- **Backend / Lakehouse track**: `T010`–`T013` → `T020`–`T025` → `T029`–`T033` → `T041`–`T042`.
- **Dashboard Frontend track**: `T014`–`T018` → `T026`–`T027` → `T034`–`T035` → `T043`.
- **Offline Security / CLI track** (can proceed independently after `T002` & `T009`): `T039` → `T040` → `T037`–`T038`.

---

## Notes

- All `src/` modules must strictly obey **Constitution VI** (zero mocks/stubs in production) and **Constitution VII** (unconditional top-level imports, zero `*_AVAILABLE` flags, fail-closed errors).
- All `src/dashboard/` DOM & SVG code must strictly obey `mandatory-secure-web-skills` (zero `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`alert()`/`confirm()`/`prompt()`, revoke `blob:` URLs).
- Never modify `ltv_database.db` manually; use `.agents/skills/` scripts if any LTV update is later requested.
- **Task T047** (`uservice-arch-reviewer`) is a mandatory governance gate before closing Feature `013-aar-replay-ui`.
