# Phase 0 Research & Architectural Decisions: After-Action Review & Mission Replay UI

**Feature**: `013-aar-replay-ui` | **Date**: `2026-11-25` | **Spec**: [spec.md](file:///home/remi/Projects/Intent-Swarm-Commander/specs/013-aar-replay-ui/spec.md)

All unknowns from the specification and technical context are resolved below. Zero `NEEDS CLARIFICATION` items remain.

---

## 1. Durable Asynchronous Unified Event Archival (`FR-006`, `SC-003`, Clarify Q1)

- **Decision**: Implement a PostgreSQL transactional outbox table (`analytics_event_outbox` in `src/uservice/analytics/models/storage/outbox.py`) written atomically inside the same database transaction as primary C2 mutations (`SmeacFacade`, `HitlFacade`, `ProcessSmeacWorkflow` activities, `CorridorFacade` / `survey_service`, and detection HITL creation in `main.py`). Run a background `UnifiedEventCompactor` (`src/uservice/analytics/operations/event_compactor.py`) managed by the FastAPI lifespan alongside `ParquetCompactor` that flushes unarchived rows (`archived_at IS NULL`) every `PARQUET_FLUSH_INTERVAL_S` (`5–15 s`, default `10 s`) to MinIO `tactical-telemetry` under `projects/{project_id}/events/dt={YYYY-MM-DD}/swarm={swarm_id}/{epoch_ms}_{rand8}.parquet` (`swarm=theater` when `swarm_id` is null). Mark outbox rows `archived_at = now()` only after MinIO `put_object` succeeds. On failure, retain rows, increment `retry_count`, persist `last_error`, emit structured error logs, and expose stall state via `GET /api/v1/analytics/archival/status` and AAR response `meta.archival_stalled`.
- **Also for Dual Timestamps (`FR-008`)**: Extend `ParquetCompactor` (`src/uservice/telemetry/operations/compactor.py`) and `TelemetryIngestor` (`src/uservice/telemetry/operations/ingestor.py`) to record `ingested_at` (`timestamp[us, tz=UTC]`) stamped at central backend ingest alongside the edge-originated `timestamp` (`source_ts`). Read paths query Parquet with DuckDB `union_by_name=true` and `COALESCE(ingested_at, timestamp)` so pre-013 historical Parquet partitions remain 100% readable without migration.
- **Rationale**: Committing the primary C2 record and its outbox row in a single PostgreSQL transaction guarantees 0% silent event loss across backend restarts or transient MinIO outages while keeping live C2 latency isolated from object-store health and maintaining `<= 15 s` nominal replay freshness (`SC-003`).
- **Alternatives Considered**:
  1. *Synchronous inline MinIO writes inside C2 endpoints* — rejected because a MinIO hiccup would stall or break live flight orders and HITL approvals.
  2. *In-memory event buffer only (without PostgreSQL outbox)* — rejected because process crashes or container restarts would permanently drop buffered orders/HITL events, violating Q1 and `SC-003`.
  3. *Querying PostgreSQL tables directly at AAR time* — rejected because splitting analytics across Postgres and MinIO breaks single-engine DuckDB timeline joins and prevents self-contained lakehouse archival (`docs/next_features_deep_dive.md`).

---

## 2. Extending `/api/v1/analytics/aar` with `track`, `timeline`, and `windows` (`FR-001`, `FR-003`, `FR-005`, `FR-007`, `FR-008`, Clarify Q5)

- **Decision**: Keep the existing `src/uservice/analytics/` DDD structure (`routes.py` → `AnalyticsFacade` → `DuckdbAarRunner`) and extend `AarQueryType` to `Literal["summary", "trajectory", "battery_decay", "detections", "track", "timeline", "windows"]`.
  - **Partition Pruning & Prefix Separation**: Before fetching Parquet objects from MinIO, `DuckdbAarRunner` filters keys by `dt=YYYY-MM-DD` (including a ±1-day padding around `[from_ts, to_ts]` to capture skewed edge timestamps and DDIL replays) and `/swarm={swarm_id}/` when `swarm_id` is supplied. Telemetry partitions (`"/events/" not in key`) and unified C2 event partitions (`"/events/" in key`) are loaded into separate DuckDB temp tables (`telemetry` and `unified_events`) with `read_parquet(?, union_by_name=true)` so their schemas never collide.
  - **`track` Query**: Uses DuckDB `time_bucket(CAST(? AS INTERVAL), source_ts)` (or `time_bucket` over `COALESCE(timestamp, ...)` converted to UTC) with `bucket_seconds` restricted to a strict integer allow-list `{1, 2, 5, 10, 30, 60}` (default `1`). Selects deterministic per-bucket representative telemetry using `arg_max(..., source_ts)` so coordinates, heading, altitude, speed, and battery stay physically coherent rather than averaging 359°/1° headings into 180°. Enforces `limit <= 20000` and returns pagination cursor metadata (`has_more`, `next_from_ts`, `window_start_ts`, `window_end_ts`) in `meta`.
  - **`timeline` Query**: Runs a normalized `UNION ALL` in DuckDB merging:
    - Telemetry detections (`metric_type = 'detection'`) and edge-autonomous avoidance alerts (`metric_type = 'alert'` restricted strictly to `extra_json` containing `"command_source": "edge_autonomous"`) from `telemetry` (carrying capture `lat`, `lon`, `alt_m`), excluding corridor MQTT alerts to avoid duplicating outbox-backed corridor milestones.
    - Unified C2 rows (`order`, `command`, `verdict`, `hitl`, `corridor`: `corridor_phase`, `corridor_override`, `corridor_report`) canonically from `unified_events`, with deterministic `event_id` deduplication preferring `unified_events`.
    Computes `skew_s = EPOCH(ingest_ts) - EPOCH(source_ts)` and `clock_skew_flagged = ABS(skew_s) > ?` (`skew_threshold_s`, default `2.0`), sorting deterministically with `ORDER BY source_ts ASC, ingest_ts ASC, event_id ASC` up to `limit <= 20000`.
  - **`windows` Query (`Clarify Q5`)**: Runs DuckDB window-function sessionization (`LAG(source_ts)`) over combined `telemetry` + `unified_events` timestamps, splitting contiguous activity whenever inactivity exceeds `gap_seconds` (default `300 s`, configurable `>= 30 s`) and returning discovered `[window_start_ts, window_end_ts, event_count, detection_count, swarm_ids, drone_ids]` ordered newest-first for the Replay UI selector and `"Latest Activity"` jump.
- **Rationale**: Extending `/analytics/aar` avoids service fragmentation, satisfies `SC-001` (`< 2 s` for 30-min multi-drone missions) via partition pruning + 1 Hz downsampling, handles DDIL/clock-skew cleanly, and keeps existing tabular `summary` / `trajectory` / `battery_decay` / `detections` callers unbroken.
- **Alternatives Considered**:
  1. *Creating a separate `replay` microservice* — rejected because `analytics` already owns DuckDB + MinIO access and `docs/next_features_deep_dive.md` specifies extending `/analytics/aar`.
  2. *Client-side downsampling over raw telemetry* — rejected because 5+ Hz multi-drone streams over 30–60 minutes easily breach the 20,000-row cap and slow UI rendering.

---

## 3. Corridor Survey Synchronization & Target Lineage Presentation (`FR-009`, `FR-012`)

- **Decision**:
  - **Corridor Overlay & Snapshot Proxy Endpoints**: Expose `GET /api/v1/analytics/replay/corridors` and `GET /api/v1/analytics/replay/corridors/{survey_id}/snapshots/{snapshot_id}` (`analytics:read`) via `AnalyticsFacade` delegating to `CorridorFacade.list_replay_overlays()` and `CorridorFacade.get_snapshot_image_for_replay()` (accepting either `analytics:read` or `swarm:read` while strictly verifying `project_id` and `survey_id` ownership). Returns surveys overlapping `[from_ts, to_ts]` (matching `project_id` / optional `swarm_id`) including `origin_pose`, timestamped `discovered_path` breadcrumbs, `CorridorSnapshot` rows (with `analytics:read`-accessible `image_proxy_url` and `captured_at`), `CorridorFinding` rows (with `detected_at`), and `unexplored_branches`.
  - **Dashboard Rendering**: Extract pure SVG drawing helpers in `src/dashboard/js/corridor.js` so `ReplayController` drives top-down plan, elevation profile, and filmstrip progress up to cursor `t` (`renderReplayState(overlays, cursorMs)`). When `origin_pose` contains valid WGS84 `lat`/`lon`, project the relative East/North offsets onto Leaflet as a dedicated replay corridor polyline layer; when `origin_pose` is absent, render smoothly in the synchronized 3D SVG panels without breaking geographic map playback (`Edge Case: Coordinate-free corridor surveys`).
  - **Target Lineage Modal Point-in-Time Presentation (deferred UX detail from `/speckit-clarify`)**: Enrich detection timeline items with `target_id` (via `ThreatFacade.list_targets` or detection correlation lookup) when available, and pass `{ highlightEventId, cursorTs }` into `MapController.openTargetLineageModal()`. The modal continues showing full multi-observation lineage (`FR-009`) while highlighting the clicked detection observation and rendering a clear `Post-cursor` badge on any observation with `detected_at > cursorTs` so reviewers see both point-in-time context and full correlated history without altering live Memgraph endpoints.
- **Rationale**: Preserves single-source relational storage for corridor 3D geometry and BFF snapshot authorization while supporting seamless time-scrub synchronization.
- **Alternatives Considered**:
  1. *Duplicating full `discovered_path` arrays into Parquet rows* — rejected as redundant with `corridor_surveys` and harder to keep consistent with BFF snapshot access checks.
  2. *Filtering out post-cursor observations in Memgraph* — rejected because hiding later correlated observations obscures target confirmation context during AAR review.

---

## 4. Tamper-Evident Signed Mission Audit Bundle & Offline Verifier (`FR-014`–`FR-017`, Clarify Q3 & Q4)

- **Decision**:
  - **Export Endpoint (`POST /api/v1/analytics/aar/export`)**: Requires `analytics:read` and validates `project_id` isolation (`Clarify Q3`). Enforces configurable export bounds (`AAR_EXPORT_MAX_WINDOW_HOURS=24`, `AAR_EXPORT_MAX_BYTES=104857600` [100 MiB], `AAR_EXPORT_MAX_SNAPSHOTS=500`) failing with HTTP `422` when exceeded (`Clarify Q4`). Fails closed (`HTTP 503`) if signing key (`AAR_SIGNING_PRIVATE_KEY_PATH` or `AAR_SIGNING_PRIVATE_KEY_PEM`) is missing or invalid (`FR-017`). Fails closed (`HTTP 404`) if any snapshot referenced by exported detections or corridor events cannot be fetched from MinIO (`Edge Case: Missing or corrupted snapshot evidence`).
  - **Bundle Contents (`.zip`)**:
    - `metadata.json`: bundle ID, schema version (`1.0`), `project_id`, `swarm_id`, `drone_id`, `from_ts`, `to_ts`, `exported_at`, `exporter_id`, `key_id`, `signature_algorithm: "Ed25519"`, `digest_algorithm: "SHA-256"`, counts, and `bounds`.
    - `tracks/telemetry_raw.parquet`: canonical raw archived telemetry tracks within the filter scope (omitting downsampled duplicates per Clarify Q4).
    - `events/timeline_events.parquet` & `events/timeline_events.json`: canonical unified timeline events sorted deterministically.
    - `corridors/surveys.json`: corridor overlay records active within scope (if any).
    - `snapshots/detections/{event_id}.jpg` & `snapshots/corridors/{snapshot_id}.jpg`: raw archived snapshot bytes fetched directly from MinIO.
    - `manifest.json`: canonical UTF-8 JSON (sorted keys, deterministic formatting) listing `{path, sha256, size_bytes}` for every non-manifest artifact in the archive, sorted lexicographically by `path`.
    - `manifest.sig`: UTF-8 Base64 Ed25519 signature computed over the exact raw bytes of `manifest.json`.
  - **Audit Trail (`FR-016`)**: Record `AuditEvent(event_type=AuditEventType.AAR_BUNDLE_EXPORTED, ...)` in PostgreSQL with `bundle_id`, `project_id`, `swarm_id`, `drone_id`, `from_ts`, `to_ts`, `artifact_count`, `key_id` before returning the archive.
  - **Offline Verifier (`src/uservice/analytics/operations/bundle_verifier.py` + `scripts/verify_audit_bundle.py`)**: Zero network, DB, or MinIO imports. Requires `--bundle <zip>` and out-of-band `--public-key <pub.pem>` (never trusting any public key inside the archive per Clarify Q3). Validates ZIP hygiene (rejects `..`, leading `/`, `\`, symlinks, duplicate archive entries, compressed/uncompressed bomb limits), parses `manifest.json`, verifies exact Ed25519 signature in `manifest.sig`, verifies zero missing files and zero unexpected files (`archive_members == manifest_paths | {"manifest.json", "manifest.sig"}`), and verifies every member's byte length + SHA-256 digest.
  - **Key Generation Helper (`scripts/generate_aar_signing_key.py`)**: Utility script generating Ed25519 PEM private/public keypairs into a caller-specified path (never checked into git).
- **Rationale**: Ed25519 + SHA-256 is directly supported by `cryptography 49.0.0` (already in `.venv`), produces compact verifiable signatures, and provides cryptographic non-repudiation for regulatory audit compliance.
- **Alternatives Considered**:
  1. *HMAC-SHA256 shared secret* — rejected because offline auditors would possess the signing secret, violating non-repudiation.
  2. *Embedding the public key inside the bundle as trust root* — rejected per Clarify Q3 because an attacker could modify files and re-sign with their own key.
  3. *Including both raw and 1 Hz downsampled tracks in the archive* — rejected per Clarify Q4 to avoid redundant bundle bloat.

---

## 5. Dashboard Replay UI, Spatial Interpolation & Live HITL Banner (`FR-001`–`FR-005`, `FR-013`, Clarify Q2)

- **Decision**:
  - **Mode Switch & Isolation (`FR-002`)**: Add a `Live` / `Replay` view toggle in the header/Replay panel (`src/dashboard/index.html`) controlled by `window.ReplayController` (`src/dashboard/js/replay.js`). When `ReplayController.isActive()` is true, `main.js` stops applying `pollTelemetry()` and `refreshTacticalOverlays()` updates to `MapController`, while `#replay-mode-banner` displays the active Replay state and UTC cursor timestamp. Exiting Replay immediately clears replay layers and triggers an immediate `pollTelemetry()` + `refreshTacticalOverlays()` restore.
  - **Background Live HITL Alert Banner (`Clarify Q2`)**: `pollHitl()` continues running while Replay is active. Instead of auto-opening `#hitl-modal`, `main.js` calls `ReplayController.showLiveHitlAlert(pending)` which updates a persistent non-blocking `#replay-live-hitl-banner` showing pending approval count/summary and a `"Switch to Live & Review"` button that exits Replay mode, restores live telemetry, and opens `#hitl-modal`.
  - **Interpolation & Prefetching (`FR-003`, `FR-005`)**: Playback uses `requestAnimationFrame` advancing `cursorMs` at `0.5x | 1x | 2x | 4x | 8x`. Per-drone position (`lat`, `lon`, `alt_m`), `battery_pct`, and shortest-arc `heading_deg` (`((b - a + 540) % 360) - 180`) are linearly interpolated between bracketing 1 Hz track points whenever `(next.ts - prev.ts) <= 10_000 ms`; wider gaps render a clear stale/signal-gap badge and hold last known coordinates without interpolation. Long missions split queries into 10-minute (or `next_from_ts` cursor-split) windows stored in an LRU window cache (`max_windows = 6`), prefetching `[window_end, window_end + 10m]` asynchronously once cursor progress crosses `65%`.
  - **XSS & Secure DOM Rules**: All DOM nodes, SVG elements, popups, and timeline lanes are constructed exclusively via `document.createElement`, `document.createElementNS`, `textContent`, `setAttribute`, and `replaceChildren`. Zero `innerHTML`, `alert()`, or `confirm()`. Blob URLs for snapshots are tracked and revoked on window eviction or Replay exit.
- **Rationale**: Keeps the existing single-page vanilla ES2022 dashboard cohesive without introducing a bundler/SPA framework, guarantees `< 250 ms` scrub updates (`SC-002`), and complies with `mandatory-secure-web-skills`.
- **Alternatives Considered**:
  1. *Blocking modal interruption during Replay* — rejected per Clarify Q2 because it breaks replay debrief flow.
  2. *Fetching an entire multi-hour mission in one call* — rejected due to the 20,000-row API cap (`FR-005`) and client memory pressure.

---

## 6. Compatibility with Existing Safety Checks & Future Feature #2 (`FR-011`)

- **Decision**: Emit structured `category="verdict"` outbox events from both `SmeacFacade.submit_smeac_order()` (Memgraph threat gating results) and `ProcessSmeacWorkflow` (`safety_check_activity` results) with normalized payload keys (`verdict`, `violations`, `command_id`, optional `ruleset_hash`, `ir_hash`, `proof_ref`, `solver`). Note the existing duplicate `@activity.defn(name="safety_check_activity")` across `smeac/operations/process.py` and `smeac/operations/safety_activity.py` documented in `docs/next_features_deep_dive.md`; Feature 013 leaves consolidating that duplicate registration to Feature #2 Step 0 while capturing verdict outputs cleanly wherever the active workflow executes.
- **Rationale**: Immediately fulfills `FR-011` with current safety and threat-gate outcomes while keeping the timeline event schema forward-compatible for Z3 proof artifacts from Feature #2.
- **Alternatives Considered**:
  1. *Deferring all verdict events until Feature #2 lands* — rejected because current safety checks and Memgraph threat conflicts already produce actionable verdicts needed in AAR today.
