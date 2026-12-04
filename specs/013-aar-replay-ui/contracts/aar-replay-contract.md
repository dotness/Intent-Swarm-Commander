# Interface Contracts: After-Action Review & Mission Replay UI

**Feature**: `013-aar-replay-ui` | **Date**: `2026-11-25` | **Spec**: [spec.md](file:///home/remi/Projects/Intent-Swarm-Commander/specs/013-aar-replay-ui/spec.md)

All C2 endpoints require a valid Bearer JWT (`auth_gateway_middleware`) and enforce strict `project_id` theater isolation.

---

## 1. Extended Analytical AAR Endpoint (`GET` & `POST /api/v1/analytics/aar`)

- **Required Scope**: `analytics:read`
- **Query / Request Parameters**:

| Field | Type | Default | Constraints / Notes |
|-------|------|---------|---------------------|
| `project_id` | `string` | `"default-theater"` | `PROJECT_SLUG_RE` (`1..64` chars) |
| `query_type` | `enum` | `"summary"` | `summary \| trajectory \| battery_decay \| detections \| track \| timeline \| windows` |
| `swarm_id` | `string \| null` | `null` | Optional swarm UUID string |
| `drone_id` | `string \| null` | `null` | Optional drone identifier |
| `from_ts` | `datetime \| null` | `null` | Inclusive lower bound (UTC ISO-8601) |
| `to_ts` | `datetime \| null` | `null` | Inclusive upper bound (UTC ISO-8601); must satisfy `to_ts >= from_ts` when both set |
| `limit` | `int` | `2000` | `1 <= limit <= 20000` |
| `bucket_seconds` | `int` | `1` | Used by `track`; allow-list `{1, 2, 5, 10, 30, 60}` (`422` otherwise) |
| `categories` | `list[string] \| string \| null` | `null` | Used by `timeline`; subset of `{detection, hitl, order, command, verdict, corridor}` |
| `skew_threshold_s` | `float` | `2.0` | Used by `timeline`; `>= 0.0` |
| `gap_seconds` | `int` | `300` | Used by `windows`; `>= 30` |

### 1.1 `query_type="track"` Response (`ApiResponse[AarQueryResponse]`)
```json
{
  "data": {
    "project_id": "default-theater",
    "query_type": "track",
    "execution_ms": 42.6,
    "row_count": 2,
    "engine": "duckdb",
    "rows": [
      {
        "bucket_ts": "2026-11-25T10:15:00+00:00",
        "source_ts": "2026-11-25T10:15:00.410000+00:00",
        "ingest_ts": "2026-11-25T10:15:00.520000+00:00",
        "swarm_id": "7b2a9d1e-...",
        "drone_id": "drone-1",
        "lat": 52.52081,
        "lon": 13.40512,
        "alt_m": 15.2,
        "heading_deg": 88.5,
        "speed_ms": 4.2,
        "battery_pct": 91.4,
        "flight_status": "active",
        "replayed": false,
        "sample_count": 5
      }
    ]
  },
  "meta": {
    "engine": "duckdb",
    "has_more": false,
    "next_from_ts": null,
    "window_start_ts": "2026-11-25T10:15:00+00:00",
    "window_end_ts": "2026-11-25T10:25:00+00:00",
    "archival_stalled": false
  }
}
```

### 1.2 `query_type="timeline"` Response (`rows` element shape)
```json
{
  "event_id": "e1d2c3b4-...",
  "source_ts": "2026-11-25T10:16:12.100000+00:00",
  "ingest_ts": "2026-11-25T10:16:15.400000+00:00",
  "skew_s": 3.3,
  "clock_skew_flagged": true,
  "category": "hitl",
  "event_type": "hitl_approved",
  "project_id": "default-theater",
  "swarm_id": "7b2a9d1e-...",
  "drone_id": "drone-1",
  "actor_id": "cmdr-alpha",
  "actor_type": "commander",
  "order_id": "0a1b2c3d-...",
  "command_id": "9f8e7d6c-...",
  "detection_event_id": "4c5d6e7f-...",
  "target_id": "tgt-12",
  "survey_id": null,
  "target_class": "truck",
  "confidence": 0.91,
  "lat": null,
  "lon": null,
  "alt_m": null,
  "snapshot_uri": "s3://tactical-snapshots/projects/default-theater/...",
  "snapshot_proxy_url": "/api/v1/analytics/detections/4c5d6e7f-.../snapshot?project_id=default-theater",
  "replayed": false,
  "summary": "HITL approved for drone-1 detection truck",
  "details": {
    "decision": "approved",
    "rationale": "Confirmed target",
    "is_threat_override": false
  }
}
```

- **Note**: Telemetry detections and edge-avoidance alerts populate capture WGS84 `lat`, `lon`, and `alt_m`; non-spatial C2/HITL events return `null` for `lat`, `lon`, and `alt_m`.

### 1.3 `query_type="windows"` Response (`rows` element shape)
```json
{
  "window_start_ts": "2026-11-25T10:14:55+00:00",
  "window_end_ts": "2026-11-25T10:22:30+00:00",
  "duration_s": 455.0,
  "event_count": 2180,
  "detection_count": 3,
  "hitl_count": 2,
  "swarm_ids": ["7b2a9d1e-..."],
  "drone_ids": ["drone-1", "drone-2"]
}
```

- **Error Responses**: `401 Unauthorized`, `403 Forbidden`, `422 Unprocessable Entity` (invalid `bucket_seconds`, `from_ts > to_ts`, invalid `categories`), `500 Internal Server Error` (`minio_unavailable`).

---

## 2. Archival Health Status Endpoint (`GET /api/v1/analytics/archival/status`)

- **Required Scope**: `analytics:read`
- **Response (`ApiResponse[ArchivalStatusResponse]`)**:
```json
{
  "data": {
    "pending_count": 0,
    "failed_count": 0,
    "oldest_pending_age_s": 0.0,
    "consecutive_failures": 0,
    "stalled": false,
    "last_flush_utc": "2026-11-25T10:22:35+00:00",
    "last_error": null
  }
}
```

---

## 3. Corridor Replay Overlay & Snapshot Endpoints (`GET /api/v1/analytics/replay/corridors`)

- **Required Scope**: `analytics:read`
- **Query Parameters**: `project_id` (default `"default-theater"`), `swarm_id` (optional), `from_ts` (optional), `to_ts` (optional).
- **Response (`ApiResponse[CorridorReplayOverlayResponse]`)**:
  - Returns `{ "surveys": CorridorReplayOverlayRecord[] }` scoped strictly to `project_id` (and `swarm_id` when given), delegating through `CorridorFacade.list_replay_overlays()` (`analytics:read` or `swarm:read`) so snapshot URLs resolve via the `analytics:read`-authorized BFF route `/api/v1/analytics/replay/corridors/{survey_id}/snapshots/{snapshot_id}?project_id={project_id}`.
  - Returns `origin_pose` (`null` when coordinate-free), timestamped `discovered_path`, `snapshots`, `findings`, and `unexplored_branches`.
- **Companion Snapshot Proxy (`GET /api/v1/analytics/replay/corridors/{survey_id}/snapshots/{snapshot_id}`)**:
  - **Required Scope**: `analytics:read` (enforces `project_id` + `survey_id` ownership via `CorridorFacade.get_snapshot_image_for_replay()`).
  - **Query Parameters**: `project_id` (default `"default-theater"`).
  - **Response (`200 OK`)**: `image/jpeg` bytes with `X-Content-Type-Options: nosniff` and `Cache-Control: private, no-store` (`404` on missing snapshot or cross-project mismatch).

---

## 4. Signed Mission Audit Bundle Export (`POST /api/v1/analytics/aar/export`)

- **Required Scope**: `analytics:read` (`Clarify Q3`, strict `project_id` theater isolation; logged as `AuditEventType.AAR_BUNDLE_EXPORTED`)
- **Request Body**:
```json
{
  "project_id": "default-theater",
  "swarm_id": "7b2a9d1e-...",
  "drone_id": null,
  "from_ts": "2026-11-25T10:14:00+00:00",
  "to_ts": "2026-11-25T10:25:00+00:00"
}
```
- **Validation & Guardrails (`Clarify Q4`, `FR-014`, `FR-017`)**:
  - `from_ts` and `to_ts` are required with `from_ts < to_ts`.
  - Window span must not exceed `AAR_EXPORT_MAX_WINDOW_HOURS` (default `24`).
  - Referenced snapshot count must not exceed `AAR_EXPORT_MAX_SNAPSHOTS` (default `500`), and assembled bundle size must not exceed `AAR_EXPORT_MAX_BYTES` (default `104857600` = `100 MiB`).
  - Signing key (`AAR_SIGNING_PRIVATE_KEY_PATH` or `AAR_SIGNING_PRIVATE_KEY_PEM`) must load cleanly before generating any response (fail-closed, zero unsigned bundles).
  - All referenced detection and corridor snapshots in scope must exist in MinIO (fail-closed `404` if any referenced snapshot is absent).
- **Success Response (`200 OK`)**:
  - Content-Type: `application/zip`
  - Headers:
    - `Content-Disposition: attachment; filename="isc-audit-bundle-{bundle_id}.zip"`
    - `X-Content-Type-Options: nosniff`
    - `Cache-Control: private, no-store`
    - `X-Bundle-Id: {bundle_id}`
    - `X-Bundle-Key-Id: {key_id}`
- **Error Responses**:
  - `401` / `403` (auth/scope failure)
  - `404` (`snapshot_evidence_missing`)
  - `422` (`invalid_time_range` or `export_limit_exceeded` prompting narrower filter)
  - `503` (`signing_key_unavailable`)
  - `500` (`minio_unavailable`)

---

## 5. Standalone Offline Bundle Verifier CLI (`scripts/verify_audit_bundle.py`)

- **Command**:
  ```bash
  python3 scripts/verify_audit_bundle.py --bundle <path/to/bundle.zip> --public-key <path/to/trusted_pub.pem> [--json]
  ```
- **Trust Model (`Clarify Q3`)**: Requires explicit out-of-band `--public-key` (Ed25519 PEM). Never inspects or trusts any public key contained inside the bundle archive. Zero network/DB/MinIO imports.
- **Exit Codes**:
  - `0`: Bundle signature, manifest completeness, and all artifact SHA-256 digests verified cleanly.
  - `1`: Verification failed (tampered signature, modified artifact, missing artifact, extra unmanifested file, path traversal/symlink entry, malformed manifest, or size ceiling exceeded).
  - `2`: Invalid CLI arguments or unreadable `--bundle` / `--public-key` path.
- **JSON Output (`--json`)**:
```json
{
  "valid": true,
  "bundle_path": "isc-audit-bundle-abc123.zip",
  "bundle_id": "abc123...",
  "signature_valid": true,
  "verified_artifact_count": 7,
  "errors": []
}
```

---

## 6. Dashboard JS Controller Contracts (`src/dashboard/js/`)

- `window.ReplayController` (`src/dashboard/js/replay.js`):
  - `init()`, `enterReplay(options?)`, `exitReplay()`, `isActive()`
  - `loadWindows()`, `jumpToLatestWindow()`, `selectWindow(fromTs, toTs)`
  - `play()`, `pause()`, `scrubTo(cursorMs)`, `stepEvent(direction)`, `setSpeed(multiplier)`
  - `toggleLayer(layerName, visible)` (`tracks | detections | hitl | c2 | corridor`)
  - `showLiveHitlAlert(pendingList)`, `clearLiveHitlAlert()`
  - `exportAuditBundle()`
- `window.MapController` (`src/dashboard/js/map.js` extensions):
  - `renderReplayTracks(droneStates)` (with stale/signal-gap visual indicator)
  - `renderReplayDetections(detectionEvents, onSelectDetection)`
  - `renderReplayCorridor(surveys, cursorMs)` (projects relative breadcrumbs onto map when `origin_pose` has WGS84 coordinates)
  - `clearReplayLayers()`
  - `openTargetLineageModal(targetId, onReviewed, { highlightEventId, cursorTs }?)`
- `window.CorridorController` (`src/dashboard/js/corridor.js` extension):
  - `renderReplayState(surveys, cursorMs)` (drives synchronized 3D plan/elevation SVG and snapshot filmstrip up to `cursorMs`)
