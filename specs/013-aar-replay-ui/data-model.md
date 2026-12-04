# Data Model: After-Action Review & Mission Replay UI

**Feature**: `013-aar-replay-ui` | **Date**: `2026-11-25` | **Spec**: [spec.md](file:///home/remi/Projects/Intent-Swarm-Commander/specs/013-aar-replay-ui/spec.md)

---

## 1. PostgreSQL Persistent Entities (`src/uservice/`)

### 1.1 `AnalyticsEventOutbox` (`analytics_event_outbox`) — `src/uservice/analytics/models/storage/outbox.py`
Transactional outbox written atomically inside the same SQLAlchemy session transaction as primary C2 operations (`SmeacFacade`, `HitlFacade`, `ProcessSmeacWorkflow` activities, `CorridorFacade` / `survey_service`, and detection HITL creation in `main.py`).

| Field | Type | Constraints | Description |
|-------|------|-------------|-------------|
| `id` | `UUID` | Primary Key (`UUIDPrimaryKeyMixin`) | Surrogate outbox row ID |
| `event_id` | `UUID` | Unique, indexed, not null | Canonical immutable unified event ID |
| `project_id` | `String(64)` | Indexed, not null, default `"default-theater"` | Theater / project isolation key |
| `swarm_id` | `String(64)` | Indexed, nullable | Owning swarm UUID string (null for theater-level events) |
| `drone_id` | `String(64)` | Indexed, nullable | Associated drone ID if single-drone scoped |
| `category` | `String(32)` | Indexed, not null | Canonical category: `order \| command \| verdict \| hitl \| corridor` |
| `event_type` | `String(64)` | Not null | `smeac_submitted \| command_generated \| command_dispatched \| safety_verdict \| hitl_requested \| hitl_approved \| hitl_rejected \| hitl_timed_out \| corridor_phase \| corridor_override \| corridor_report` |
| `source_ts` | `DateTime(tz)` | Indexed, not null | Origin event occurrence timestamp (UTC) |
| `ingest_ts` | `DateTime(tz)` | Not null | Central C2 backend recording timestamp (UTC) |
| `actor_id` | `String(255)` | Not null | Acting commander, agent, or system component identifier |
| `actor_type` | `String(32)` | Not null | `commander \| agent \| system` |
| `order_id` | `String(64)` | Nullable, indexed | Originating SMEAC order ID for causal linking |
| `command_id` | `String(64)` | Nullable, indexed | Associated `SwarmCommand` ID |
| `detection_event_id` | `String(64)` | Nullable | Linked detection telemetry `event_id` (for vision HITL) |
| `target_id` | `String(64)` | Nullable | Correlated `TargetEntity` ID if known |
| `survey_id` | `String(64)` | Nullable | Associated `CorridorSurvey` ID if corridor-related |
| `snapshot_uri` | `Text` | Nullable | Optional `s3://tactical-snapshots/...` reference |
| `summary` | `Text` | Not null | Human-readable timeline summary |
| `payload_json` | `JSONB` | Not null, default `{}` | Structured event metadata (verdicts, rationale, threat IDs, optional Feature #2 proof hashes) |
| `archived_at` | `DateTime(tz)` | Indexed, nullable | UTC timestamp when compacted to MinIO Parquet (`NULL` = pending) |
| `retry_count` | `Integer` | Not null, default `0` | Consecutive failed MinIO flush attempts |
| `last_error` | `Text` | Nullable | Last failure message recorded on deferred compaction |
| `created_at` | `DateTime(tz)` | Not null, default `now(utc)` | Outbox insertion timestamp |

**Outbox State Transitions**:
```text
PENDING (archived_at = NULL, retry_count = 0)
   ├──[MinIO put_object succeeds]──> ARCHIVED (archived_at = utcnow)
   └──[MinIO put_object fails]─────> RETRYING (archived_at = NULL, retry_count += 1, last_error = err)
                                         ├──[retry succeeds]──> ARCHIVED (archived_at = utcnow)
                                         └──[age > 30s or retry_count >= 1]──> STALLED alert exposed
```

### 1.2 `AuditEventType` Extension (`src/uservice/operation/audit.py` & `database/engine.py`)
- Add `AAR_BUNDLE_EXPORTED = "aar_bundle_exported"` to `AuditEventType`.
- Register idempotent PostgreSQL DDL in `init_db()`: `ALTER TYPE auditeventtype ADD VALUE IF NOT EXISTS 'AAR_BUNDLE_EXPORTED'`.

---

## 2. MinIO Parquet Lakehouse Schemas (`tactical-telemetry` bucket)

### 2.1 Telemetry Parquet Partition Schema (Extended)
**Path Pattern**: `projects/{project_id}/dt={YYYY-MM-DD}/swarm={swarm_id}/{epoch_ms}_{rand8}.parquet`

Preserves all existing 19 columns and appends `ingested_at` (`pa.timestamp("us", tz="UTC")`):

| Column | Arrow Type | Description |
|--------|------------|-------------|
| `event_id` | `string` | Telemetry event UUID |
| `timestamp` | `timestamp[us, tz=UTC]` | Edge-reported source/origin timestamp (`source_ts`) |
| `ingested_at` | `timestamp[us, tz=UTC]` | Central MQTT ingest timestamp (`ingest_ts`; `COALESCE(ingested_at, timestamp)` on legacy files) |
| `project_id` | `string` | Theater slug |
| `swarm_id` | `string` | Swarm UUID string |
| `drone_id` | `string` | Drone identifier |
| `metric_type` | `string` | `navigation \| battery \| health \| detection \| alert` |
| `lat`, `lon`, `alt_m` | `float64` | WGS84 position and altitude (m) |
| `heading_deg`, `speed_ms`, `battery_pct` | `float32` | Kinematic & power state |
| `flight_status` | `string` | Flight status or `survey_<phase>` |
| `target_class` | `string` (nullable) | Detected class name |
| `confidence` | `float32` (nullable) | Detection confidence `[0.0, 1.0]` |
| `snapshot_uri` | `string` (nullable) | `s3://tactical-snapshots/...` URI |
| `mission_id` | `string` (nullable) | Mission/command ID |
| `replayed` | `bool` | `True` when buffered during DDIL disconnect and replayed after reconnect |
| `extra_json` | `string` (nullable) | Serialized `SwarmTelemetryEvent.extra` JSON |

### 2.2 Unified C2 Events Parquet Partition Schema (New)
**Path Pattern**: `projects/{project_id}/events/dt={YYYY-MM-DD}/swarm={swarm_id}/{epoch_ms}_{rand8}.parquet` (uses `swarm=theater` when `swarm_id` is null).

| Column | Arrow Type | Description |
|--------|------------|-------------|
| `event_id` | `string` | Outbox canonical `event_id` |
| `source_ts` | `timestamp[us, tz=UTC]` | Event occurrence timestamp |
| `ingest_ts` | `timestamp[us, tz=UTC]` | Central backend recording timestamp |
| `project_id` | `string` | Theater slug |
| `swarm_id` | `string` (nullable) | Swarm UUID string |
| `drone_id` | `string` (nullable) | Drone identifier |
| `category` | `string` | `order \| command \| verdict \| hitl \| corridor` |
| `event_type` | `string` | Specific C2/HITL/corridor event type |
| `actor_id` | `string` | Commander, agent, or system actor ID |
| `actor_type` | `string` | `commander \| agent \| system` |
| `order_id` | `string` (nullable) | Originating SMEAC order ID |
| `command_id` | `string` (nullable) | Associated swarm command ID |
| `detection_event_id` | `string` (nullable) | Triggering detection event ID |
| `target_id` | `string` (nullable) | Correlated target entity ID |
| `survey_id` | `string` (nullable) | Associated corridor survey ID |
| `snapshot_uri` | `string` (nullable) | Optional snapshot reference URI |
| `summary` | `string` | Human-readable event description |
| `payload_json` | `string` | Serialized JSON details (verdict violations/proof, HITL rationale, command params) |

---

## 3. DuckDB Query Read Models (`src/uservice/analytics/models/contract/aar.py`)

### 3.1 `DownsampledFlightTrackPoint` (`query_type="track"`)
| Field | Type | Description |
|-------|------|-------------|
| `bucket_ts` | `datetime (UTC)` | `time_bucket` start timestamp |
| `source_ts` | `datetime (UTC)` | Representative sample `timestamp` (`arg_max(..., source_ts)`) |
| `ingest_ts` | `datetime (UTC)` | Representative sample `ingested_at` |
| `swarm_id` | `str` | Swarm identifier |
| `drone_id` | `str` | Drone identifier |
| `lat`, `lon`, `alt_m` | `float` | Position and altitude (m) |
| `heading_deg`, `speed_ms`, `battery_pct` | `float` | Heading `[0, 360)`, speed (m/s), battery `[0, 100]` |
| `flight_status` | `str` | Active status string |
| `replayed` | `bool` | DDIL buffered-replay indicator |
| `sample_count` | `int` | Raw samples collapsed into this bucket |

### 3.2 `UnifiedMissionTimelineEvent` (`query_type="timeline"`)
| Field | Type | Description |
|-------|------|-------------|
| `event_id` | `str` | Unique event identifier |
| `source_ts` | `datetime (UTC)` | Primary chronological sort key |
| `ingest_ts` | `datetime (UTC)` | Tie-break sort key & audit ingest timestamp |
| `skew_s` | `float` | `round(epoch(ingest_ts) - epoch(source_ts), 3)` |
| `clock_skew_flagged` | `bool` | `abs(skew_s) > skew_threshold_s` (default `2.0 s`) |
| `category` | `str` | `detection \| hitl \| order \| command \| verdict \| corridor` |
| `event_type` | `str` | Fine-grained subtype (`detection`, `edge_avoidance`, `smeac_submitted`, `safety_verdict`, `hitl_approved`, etc.) |
| `project_id`, `swarm_id`, `drone_id` | `str \| None` | Scope identifiers |
| `actor_id`, `actor_type` | `str \| None` | Actor identity and type (`commander \| agent \| system`) |
| `order_id`, `command_id`, `detection_event_id`, `target_id`, `survey_id` | `str \| None` | Causal cross-reference IDs |
| `target_class`, `confidence` | `str \| float \| None` | Populated on detections |
| `lat`, `lon`, `alt_m` | `float \| None` | Capture WGS84 coordinates and altitude (m) for telemetry detections/alerts (`None` for non-spatial C2 events) |
| `snapshot_uri`, `snapshot_proxy_url` | `str \| None` | Raw S3 URI and authenticated BFF proxy path (`/api/v1/analytics/detections/{id}/snapshot?project_id=...` or `/api/v1/analytics/replay/corridors/{survey_id}/snapshots/{snapshot_id}?project_id=...`) |
| `replayed` | `bool` | `True` if delivered via DDIL replay spool |
| `summary` | `str` | Concise display text |
| `details` | `dict[str, Any]` | Parsed `payload_json` / `extra_json` metadata (rationale, violations, proof hashes, etc.) |

### 3.3 `ArchivedActivityWindow` (`query_type="windows"`)
| Field | Type | Description |
|-------|------|-------------|
| `window_start_ts` | `datetime (UTC)` | First `source_ts` in contiguous session |
| `window_end_ts` | `datetime (UTC)` | Last `source_ts` in contiguous session |
| `duration_s` | `float` | Window span in seconds |
| `event_count` | `int` | Total telemetry + unified event records |
| `detection_count` | `int` | Target detections in window |
| `hitl_count` | `int` | HITL governance events in window |
| `swarm_ids` | `list[str]` | Distinct swarms active in window |
| `drone_ids` | `list[str]` | Distinct drones active in window |

---

## 4. Corridor Replay Overlay Model (`CorridorReplayOverlayRecord`)

Returned by `GET /api/v1/analytics/replay/corridors`:

- `survey_id`, `project_id`, `swarm_id`, `smeac_order_id`, `command_id`, `lead_scout_drone_id`, `staging_hold_drone_ids`
- `corridor_descriptor`, `requested_distance_m`, `surveyed_distance_m`, `return_to_origin`, `min_altitude_m`, `max_altitude_m`
- `status`, `phase`, `completion_reason`, `started_at`, `completed_at`
- `origin_pose` (optional `{lat, lon, abs_alt_m, rel_alt_m, initial_heading_deg}` — geographic map projection active only when `lat`/`lon` present)
- `discovered_path`: ordered 3D breadcrumbs (`{sequence, phase, rel_x_m, rel_y_m, rel_z_m, heading_deg, cumulative_distance_m, width_m, height_m, timestamp}`)
- `snapshots`: ordered `CorridorSnapshot` items with `captured_at`, `rel_x_m`, `rel_y_m`, `rel_z_m`, `heading_deg`, `cumulative_distance_m`, `visual_confidence`, `corridor_open`, `structural_tags`, `image_proxy_url` (resolving via the `analytics:read`-scoped BFF endpoint `/api/v1/analytics/replay/corridors/{survey_id}/snapshots/{snapshot_id}?project_id={project_id}` with strict `project_id` + `survey_id` ownership verification)
- `findings`: ordered `CorridorFinding` items with `detected_at`, `finding_type`, `label`, `confidence`, `matches_mission_interest`, `rel_x_m`, `rel_y_m`, `rel_z_m`, `snapshot_id`
- `unexplored_branches`: recorded fork branches (`{relative_pose, heading_deg, snapshot_id, estimated_width_m, detected_at}`)

---

## 5. Signed Mission Audit Bundle Entities

### 5.1 `SignedMissionAuditBundle` (ZIP Archive Layout)
```text
isc-audit-bundle-{bundle_id}.zip
├── metadata.json                         # Scope, counts, exporter_id, key_id, algorithms
├── tracks/
│   └── telemetry_raw.parquet             # Canonical raw tracks (no downsampled copy per Q4)
├── events/
│   ├── timeline_events.parquet           # Unified timeline events in columnar format
│   └── timeline_events.json              # Canonical sorted JSON copy for direct inspection
├── corridors/                            # Included when corridor surveys overlap scope
│   └── surveys.json                      # CorridorReplayOverlayRecord[]
├── snapshots/
│   ├── detections/{event_id}.jpg         # Referenced detection JPEGs from MinIO
│   └── corridors/{snapshot_id}.jpg       # Referenced corridor JPEGs from MinIO
├── manifest.json                         # Canonical JSON: sha256 + byte_size per artifact
└── manifest.sig                          # Base64 Ed25519 signature over raw manifest.json bytes
```

### 5.2 `BundleManifest` (`manifest.json`)
- `manifest_version`: `"1.0"`
- `bundle_id`: UUID string
- `created_at`: UTC ISO-8601 string
- `digest_algorithm`: `"SHA-256"`
- `signature_algorithm`: `"Ed25519"`
- `key_id`: string identifying the signing key (advisory metadata only; offline verification trusts strictly the out-of-band `--public-key`)
- `artifacts`: sorted list of `{ "path": str, "sha256": hex64, "size_bytes": int }` covering every member in the archive except `manifest.json` and `manifest.sig`.

### 5.3 `BundleVerificationResult`
- `valid`: `bool`
- `bundle_path`: `str`
- `bundle_id`: `str | None`
- `signature_valid`: `bool`
- `verified_artifact_count`: `int`
- `errors`: `list[{ "code": str, "path": str | None, "detail": str }]`
  - Error codes: `KEY_MISSING`, `ARCHIVE_INVALID`, `PATH_TRAVERSAL`, `SIGNATURE_MISSING`, `SIGNATURE_INVALID`, `MANIFEST_INVALID`, `ARTIFACT_MISSING`, `ARTIFACT_TAMPERED`, `ARTIFACT_UNEXPECTED`, `ARCHIVE_LIMIT_EXCEEDED`.

---

## 6. Dashboard Client State (`MissionReplaySession`)

Maintained in `src/dashboard/js/replay.js` (`window.ReplayController`):
- `mode`: `"live" | "replay"`
- `filters`: `{ projectId, swarmId, droneId, fromTs, toTs, bucketSeconds }`
- `playback`: `{ cursorMs, startMs, endMs, playing, speed }` (`speed ∈ {0.5, 1, 2, 4, 8}`)
- `layers`: `{ tracks: true, detections: true, hitl: true, c2: true, corridor: true }`
- `windowCache`: bounded `Map<windowKey, { startMs, endMs, trackPointsByDrone, timelineEvents, loadedAtMs }>` (max `6` 10-minute windows; evicts LRU + revokes associated snapshot `blob:` URLs)
- `corridorOverlays`: array of `CorridorReplayOverlayRecord` for the active session
- `liveHitlAlert`: `{ count, latestDecision }` surfaced in non-blocking `#replay-live-hitl-banner` while in Replay mode (`Clarify Q2`).
