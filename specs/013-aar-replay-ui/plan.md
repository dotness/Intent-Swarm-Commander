# Implementation Plan: After-Action Review & Mission Replay UI

**Branch**: `013-aar-replay-ui` | **Date**: `2026-11-25` | **Spec**: [spec.md](file:///home/remi/Projects/Intent-Swarm-Commander/specs/013-aar-replay-ui/spec.md)

**Input**: Feature specification from `/specs/013-aar-replay-ui/spec.md`

## Summary

Deliver an integrated After-Action Review (AAR) and Mission Replay capability across the analytical lakehouse backend, commander dashboard, and offline compliance tooling (`Common_Operational_Picture_AAR_Replay` → `Shared_Operational_Picture`). Extending the existing `src/uservice/analytics/` DDD domain rather than introducing a new microservice, the backend introduces a PostgreSQL transactional outbox (`analytics_event_outbox`) and `UnifiedEventCompactor` (5–15s micro-batching to MinIO `projects/{project_id}/events/dt=.../swarm=.../*.parquet` with retry and stall alerting per Clarify Q1), records `ingested_at` alongside edge `timestamp` for dual-timestamp clock-skew detection (`FR-008`), and extends `/api/v1/analytics/aar` with partition-pruned DuckDB queries `track` (1s `time_bucket` downsampling), `timeline` (chronological merge of telemetry detections/avoidance/corridor alerts with C2 orders, commands, safety verdicts, and HITL lifecycle events), and `windows` (auto-detected historical activity sessions per Clarify Q5). A corridor replay endpoint (`GET /api/v1/analytics/replay/corridors` and companion snapshot proxy `GET /api/v1/analytics/replay/corridors/{survey_id}/snapshots/{snapshot_id}`) synchronizes 3D corridor paths, snapshots, findings, and unexplored branches via `CorridorFacade`. In `src/dashboard/`, a dedicated **Replay** view isolates the Leaflet map from live telemetry overwrites, routes pending live HITL alerts to a non-blocking `"Switch to Live & Review"` banner (Clarify Q2), smoothly interpolates drone tracks with signal-gap handling and bounded LRU window prefetching, renders detection snapshots and target lineage, and supports all 5 independent layer toggles. Finally, `POST /api/v1/analytics/aar/export` builds and Ed25519/SHA-256 signs a self-contained Mission Audit Bundle of canonical raw tracks, timeline events, and verified snapshots within configurable window/size guardrails (Clarify Q3 & Q4), accompanied by the zero-network offline CLI verifier `scripts/verify_audit_bundle.py`.

## Technical Context

**Language/Version**: Python 3.12+ (backend microservices, DuckDB/PyArrow lakehouse, Ed25519 bundle exporter/verifier), JavaScript ES2022 (dashboard Replay UI & Playwright E2E)

**Primary Dependencies**: FastAPI, Pydantic v2, SQLAlchemy 2.0 (`asyncio`), `asyncpg`, `duckdb` (`2.0.0`), `pyarrow` (`26.0.1`), `boto3`, `cryptography` (`49.0.0`, Ed25519 & SHA-256), `temporalio`, Leaflet `1.9.4`, Playwright (zero new packages beyond `pyproject.toml`)

**Storage**: PostgreSQL (`analytics_event_outbox`, `audit_events`, existing `smeac_orders`, `swarm_commands`, `hitl_decisions`, `corridor_surveys`, `corridor_snapshots`, `corridor_findings`), MinIO `tactical-telemetry` (Hive-partitioned telemetry & unified event Parquet objects), MinIO `tactical-snapshots` (detection & corridor JPEGs)

**Testing**: `pytest` (hermetic unit, API/RBAC security, and contract tests bound strictly to `127.0.0.1`), Playwright (`npx playwright test`) for live Docker Compose zero-mock E2E fly-and-detect → Replay → signed bundle export + offline CLI verification

**Target Platform**: Linux (Docker Compose stack: PostgreSQL, Temporal, Mosquitto, MinIO, Memgraph, FastAPI `backend`, `dashboard`, `virtual_cam`, `edge_drone`, `drone_sim` PX4 SITL) + standalone air-gapped CLI host for offline audit bundle verification

**Project Type**: Distributed C2 microservice backend (`src/uservice/`), web dashboard frontend (`src/dashboard/`), operational scripts (`scripts/`), and test suite (`tests/`)

**Performance Goals**: `< 2.0 s` initial load for a 30-minute multi-drone mission up to 5 drones (`SC-001`), `< 250 ms` timeline scrub DOM/map update (`SC-002`), `<= 15 s` nominal end-to-end event archival freshness via 5–15s micro-batching (`SC-003`), stall-free continuous multi-window lookahead prefetching (`SC-002`)

**Constraints**: Constitution VI (zero mocks/stubs in `src/`, hermetic unit/contract tests), Constitution VII (single-path success logic, unconditional top-level imports, zero `*_AVAILABLE` flags or unsigned/mock fallbacks), `mandatory-secure-web-skills` (JWT/RBAC `analytics:read` + theater isolation, parameterized DuckDB/SQLAlchemy queries, zip-slip protection, zero `innerHTML`/`alert()`/`confirm()`), `20,000` rows per AAR query ceiling, configurable bundle export bounds (`24 h` / `100 MiB` / `500` snapshots default), fail-closed missing signing key or missing snapshot evidence

**Scale/Scope**: Single-node C2 deployments (1–5 active drones per swarm, 30+ min flights exceeding 20k raw samples requiring bounded time-window pagination), 5 toggleable Replay layers, out-of-band Ed25519 public-key verification

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Pre-Design | Post-Design | Verification Notes |
|-----------|------------|-------------|--------------------|
| **I. Cone of Uncertainty (LTV)** | PASS | PASS | Directly realizes `Common_Operational_Picture_AAR_Replay` converging on Node Point `Shared_Operational_Picture` and EU AI Act tamper-evident audit requirements. |
| **II. Cynefin Domain Assessment** | PASS | PASS | Logged as **Complicated** (`ISC_Evolution_2026_11` in `scripts/update_cone_2026_11.py`) — deterministic lakehouse queries, outbox compaction, spatial interpolation, and cryptographic manifests. |
| **III. Execution via OODA Loops** | PASS | PASS | Structured into 4 incremental deliverables (`track` + playback → `timeline` + detections/HITL → C2/corridors/skew → signed export + offline verifier) matching `docs/next_features_deep_dive.md`. |
| **IV. Guard Against False Cones** | PASS | PASS | Reuses existing DuckDB, PyArrow, MinIO, `cryptography`, and Leaflet stack (`pyproject.toml`); avoids heavyweight SPA rewrites, redundant secondary databases, or self-signed embedded trust keys. |
| **V. Script Organization** | PASS | PASS | Standalone verifier CLI (`scripts/verify_audit_bundle.py`) and dev keygen helper (`scripts/generate_aar_signing_key.py`) live exclusively in `scripts/`; core verification logic stays testable in `src/uservice/analytics/operations/bundle_verifier.py`. |
| **VI. Production Purity & Test Isolation** | PASS | PASS | Zero mocks/stubs in `src/`. Hermetic tests in `tests/` validate DuckDB/outbox/signing/RBAC locally without outbound internet; Playwright E2E exercises real live telemetry, detections, HITL, Replay, and offline CLI verification. |
| **VII. Single-Path Success Logic** | PASS | PASS | Unconditional top-level `duckdb`, `pyarrow`, `cryptography` imports; zero `*_AVAILABLE` flags; missing MinIO, missing snapshot bytes, or missing Ed25519 signing key fail closed explicitly with HTTP `500`/`404`/`503` (never returning fake tracks or unsigned bundles). |

## Project Structure

### Documentation (this feature)

```text
specs/013-aar-replay-ui/
├── plan.md                              # This file (/speckit-plan command output)
├── research.md                          # Phase 0 output (/speckit-plan command)
├── data-model.md                        # Phase 1 output (/speckit-plan command)
├── quickstart.md                        # Phase 1 output (/speckit-plan command)
├── contracts/                           # Phase 1 output (/speckit-plan command)
│   └── aar-replay-contract.md
└── tasks.md                             # Phase 2 output (/speckit-tasks command - NOT created by /speckit-plan)
```

### Source Code (repository root)

```text
src/
├── uservice/
│   ├── analytics/
│   │   ├── api/routes.py                    # Extended: GET/POST /analytics/aar (track/timeline/windows), GET /analytics/archival/status, GET /analytics/replay/corridors, GET /analytics/replay/corridors/{survey_id}/snapshots/{snapshot_id}, POST /analytics/aar/export
│   │   ├── facade/analytics.py              # Extended: RBAC + project isolation, archival status, corridor replay & snapshot proxy delegation (CorridorFacade), detection target enrichment (ThreatFacade), signed bundle export + audit log
│   │   ├── models/
│   │   │   ├── contract/aar.py              # Extended: track, timeline, windows, export, archival status, corridor overlay & verification result Pydantic v2 schemas
│   │   │   └── storage/outbox.py            # NEW: AnalyticsEventOutbox SQLAlchemy ORM model (durable transactional outbox)
│   │   └── operations/
│   │       ├── duckdb_runner.py             # Extended: partition pruning, union_by_name, time_bucket tracks, UNION ALL timeline + skew flags, windows sessionization, raw export loader
│   │       ├── event_compactor.py           # NEW: UnifiedEventCompactor (5-15s Parquet micro-batcher to MinIO events/ + stall metrics) & outbox helper
│   │       ├── bundle_exporter.py           # NEW: Signed Mission Audit Bundle .zip builder (canonical raw tracks, events, verified MinIO snapshots, SHA-256 manifest, Ed25519 signature, size/window caps)
│   │       └── bundle_verifier.py           # NEW: Pure offline verifier core (zero DB/MinIO/network imports; zip-slip hardening, out-of-band Ed25519 public key + SHA-256 checks)
│   ├── corridor/
│   │   ├── facade/corridor.py               # Extended: list_replay_overlays() & get_snapshot_image_for_replay() accepting analytics:read or swarm:read with project/survey ownership check
│   │   └── operations/survey_service.py     # Extended: emit corridor_phase, corridor_override, corridor_report into AnalyticsEventOutbox in same transaction
│   ├── database/engine.py                   # Extended: register AnalyticsEventOutbox & idempotent ALTER TYPE auditeventtype ADD VALUE IF NOT EXISTS 'AAR_BUNDLE_EXPORTED'
│   ├── hitl/facade/hitl.py                  # Extended: enqueue hitl_requested, hitl_approved, hitl_rejected, and add record_timeout() (hitl_timed_out) outbox events in same DB transaction
│   ├── main.py                              # Extended: start/stop UnifiedEventCompactor in lifespan & emit outbox event on detection-triggered HITL creation
│   ├── operation/audit.py                   # Extended: AuditEventType.AAR_BUNDLE_EXPORTED
│   ├── smeac/
│   │   ├── facade/smeac.py                  # Extended: enqueue smeac_submitted, command_generated, safety_verdict (threat gate) into outbox
│   │   └── operations/process.py            # Extended: enqueue safety_verdict (safety_check_activity) & command_dispatched into outbox
│   └── telemetry/
│       ├── models/contract/events.py        # Extended: optional ingested_at timestamp field on telemetry event model
│       ├── operations/compactor.py          # Extended: persist ingested_at column in telemetry Parquet schema
│       └── operations/ingestor.py           # Extended: stamp central ingested_at (UTC) upon MQTT ingest
└── dashboard/
    ├── index.html                           # Extended: Live/Replay mode switcher, Replay state & non-blocking live HITL banners, timeline scrubber, speed/step/layer controls, Export Bundle button
    ├── css/style.css                        # Extended: Replay timeline lanes, clock-skew badges, live HITL alert banner, and layer toggle styling
    └── js/
        ├── api.js                           # Extended: fetchAarReplay, fetchAarWindows, fetchReplayCorridors, fetchArchivalStatus, exportAarBundle
        ├── corridor.js                      # Extended: expose renderReplayState(surveys, cursorMs) reusing XSS-safe SVG top-down plan, elevation & filmstrip
        ├── main.js                          # Extended: Live/Replay mode guard isolating map overwrites & routing live HITL to ReplayController.showLiveHitlAlert()
        ├── map.js                           # Extended: replay track markers (with signal-gap indicator), detection markers, georeferenced corridor overlay, & highlight/post-cursor support in lineage modal
        └── replay.js                        # NEW: ReplayController (LRU 10m window cache + lookahead prefetch, rAF interpolation, timeline scrubber, 5 layer toggles, clock-skew inspector, bundle download)

scripts/
├── generate_aar_signing_key.py              # NEW: Dev/CI Ed25519 keypair generator (writes PEM files to caller path; never committed)
└── verify_audit_bundle.py                   # NEW: Standalone zero-network offline audit bundle verifier CLI wrapping bundle_verifier.py

docker-compose.yml                           # Extended: pass AAR_SIGNING_* and AAR_EXPORT_MAX_* env vars to backend

tests/
├── unit/
│   ├── test_aar_replay_queries.py           # NEW: DuckDB track time_bucket, timeline UNION ALL, clock skew, DDIL replayed sorting, windows sessionization, partition pruning
│   ├── test_unified_event_outbox.py         # NEW: Transactional outbox durability, MinIO outage retry/stall alerting, zero silent loss
│   └── test_aar_bundle_export_and_verify.py # NEW: Ed25519 sign/verify, out-of-band key enforcement, tamper/missing/extra file detection, zip-slip rejection, size/window caps, fail-closed missing key/snapshot
├── contract/
│   └── test_aar_replay_contract.py          # NEW: HTTP contracts (401/403/404/422/503/500), cross-project IDOR isolation, download headers, CLI exit codes
└── e2e/
    └── prod_aar_replay.spec.js              # NEW: Live fly-and-detect + HITL -> Replay scrub + snapshot + target lineage + live HITL banner + signed bundle export + offline CLI verify
```

**Structure Decision**: Extends the existing `uservice` DDD domain packages (`analytics`, `smeac`, `hitl`, `corridor`, `telemetry`, `operation`) and vanilla ES2022 dashboard (`src/dashboard/`) without introducing new services or build tooling. Cross-domain interactions from `analytics` to `corridor` and `threat` strictly traverse `CorridorFacade` and `ThreatFacade`.

## Implementation Increments

Aligning directly with `docs/next_features_deep_dive.md` and prioritized user stories (`US1`–`US4`):

1. **Increment 1 (`US1` — Track Playback & Window Discovery)**: Add `ingested_at` to telemetry Parquet, implement DuckDB `track` (`time_bucket` + `arg_max`) and `windows` queries with partition pruning and pagination `meta`, build `ReplayController` mode isolation, window discovery/`"Latest Activity"`, rAF spatial interpolation, signal-gap handling, LRU prefetching, and background live HITL alert banner (`Clarify Q2`, `Q5`).
2. **Increment 2 (`US2` — Unified Timeline, Detections & HITL Governance)**: Add `AnalyticsEventOutbox` + `UnifiedEventCompactor` (5–15s micro-batching + stall status per Clarify Q1), wire HITL lifecycle emitters (`hitl_requested`, `hitl_approved`, `hitl_rejected`, plus explicit `HitlFacade.record_timeout()` for `hitl_timed_out`), implement DuckDB `timeline` query with `skew_s`/`clock_skew_flagged`, and wire synchronized detection map/timeline markers opening archived snapshots and target lineage modal.
3. **Increment 3 (`US3` — Orders, Commands, Verdicts & Corridor Overlays)**: Wire SMEAC, command, safety verdict (threat gate + `safety_check_activity`), and corridor outbox emitters; expose `GET /api/v1/analytics/replay/corridors` and `GET /api/v1/analytics/replay/corridors/{survey_id}/snapshots/{snapshot_id}` via `CorridorFacade`; wire independent 5-layer toggles, clock-skew inspector, and synchronized 3D corridor SVG + optional georeferenced map overlay.
4. **Increment 4 (`US4` — Signed Mission Audit Bundle & Offline CLI Verifier)**: Implement `MissionBundleExporter` (`POST /api/v1/analytics/aar/export`, `AuditEventType.AAR_BUNDLE_EXPORTED`, canonical raw tracks + verified snapshots + SHA-256 manifest + Ed25519 signature + configurable bounds per Clarify Q3 & Q4), pure offline `bundle_verifier.py` + `scripts/verify_audit_bundle.py`, keygen helper `scripts/generate_aar_signing_key.py`, and Playwright + CLI E2E verification.

## Security Design & Verification Plan

Following `mandatory-secure-web-skills`:

1. **Authentication, RBAC & Theater Isolation (`Clarify Q3`, `FR-016`)**:
   - Every new/extended endpoint (`/analytics/aar`, `/analytics/archival/status`, `/analytics/replay/corridors`, `/analytics/replay/corridors/{survey_id}/snapshots/{snapshot_id}`, `/analytics/aar/export`) passes `auth_gateway_middleware` and enforces `require_scopes(["analytics:read"])` plus `self.require_scope("analytics:read")` in `AnalyticsFacade` (with `CorridorFacade.list_replay_overlays()` and `get_snapshot_image_for_replay()` accepting `analytics:read` or `swarm:read`).
   - All DuckDB queries, outbox reads, corridor overlays, and snapshot retrievals strictly filter by `project_id` (`PROJECT_SLUG_RE`) and validate `survey.project_id == project_id` via `CorridorFacade` / `ThreatFacade` to block cross-tenant IDOR.
   - Every bundle export records an immutable `AuditEvent(event_type=AuditEventType.AAR_BUNDLE_EXPORTED, actor_id=user["sub"], ...)` before returning bytes.
2. **SQL Injection & DuckDB Parameterization**:
   - PostgreSQL outbox operations use SQLAlchemy 2.0 ORM bound queries exclusively.
   - DuckDB queries use bound `?` parameters for `project_id`, `swarm_id`, `drone_id`, `from_ts`, `to_ts`, `skew_threshold_s`, `gap_seconds`, and `limit`. Dynamic `time_bucket` interval strings are resolved strictly through a constant Python mapping `{1: "1 second", 2: "2 seconds", 5: "5 seconds", 10: "10 seconds", 30: "30 seconds", 60: "60 seconds"}` (HTTP `422` otherwise) — never interpolating unvalidated user strings into SQL.
3. **File, Object Key & Archive Path Security**:
   - Every MinIO read/write validates object keys via `validate_object_key()`.
   - Exported bundle member paths are constructed strictly from validated UUIDs/allow-listed filenames; snapshot downloads verify S3 bucket membership (`MinioStore.SNAPSHOT_BUCKET`).
   - `bundle_verifier.py` rejects any ZIP entry containing `..`, leading `/`, `\`, null bytes, symlink mode bits (`S_ISLNK`), duplicate filenames, uncompressed size/entry bomb thresholds, missing manifest members, or unlisted extra archive files.
   - `POST /api/v1/analytics/aar/export` responds with `Content-Type: application/zip`, `Content-Disposition: attachment; filename="isc-audit-bundle-{bundle_id}.zip"`, `X-Content-Type-Options: nosniff`, and `Cache-Control: private, no-store`.
4. **Cryptographic Integrity & Fail-Closed Key Handling (`Clarify Q3`, `FR-017`)**:
   - Signing uses Ed25519 over canonical `manifest.json` bytes with SHA-256 per-artifact digests (`cryptography 49.0.0`).
   - Private keys are loaded strictly from runtime config (`AAR_SIGNING_PRIVATE_KEY_PATH` or `AAR_SIGNING_PRIVATE_KEY_PEM`), never committed to source, never logged in plain text, and never replaced with ephemeral/default keys (`HTTP 503` fail-closed on missing/invalid key).
   - Offline verification strictly requires an out-of-band trusted `--public-key` PEM file; self-asserted keys inside a bundle are never trusted.
5. **XSS-Safe Frontend DOM & Resource Cleanup (`src/dashboard/`)**:
   - `src/dashboard/js/replay.js` and edits to `map.js`, `corridor.js`, and `main.js` MUST construct DOM and SVG nodes exclusively via `document.createElement()`, `document.createElementNS()`, `textContent`, `setAttribute()`, and `replaceChildren()`. Zero `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, `eval()`, `alert()`, `confirm()`, or `prompt()`.
   - Snapshot `blob:` URLs fetched via authenticated `fetchSnapshotBlobUrl()` MUST be revoked on LRU window eviction and Replay mode exit.
6. **Test Network Binding**:
   - All hermetic `pytest` test fixtures and local servers bind strictly to `127.0.0.1` / `localhost` (`0.0.0.0` prohibited in test harnesses).
7. **Tracked `TODO(security)` Global Deferrals (Explicitly Out of Feature 013 Scope)**:
   - `TODO(security)`: Central wildcard CORS (`allow_origins=["*"]` in `src/uservice/main.py`) and platform-wide HTTP rate-limiting middleware remain tracked at the platform level outside Feature 013.
   - `TODO(security)`: Migrating dashboard Bearer JWT storage (`src/dashboard/js/auth.js` `sessionStorage`/`localStorage`) to `HttpOnly`/`Secure`/`SameSite` cookies, Leaflet CDN Subresource Integrity (`SRI`) / vendoring, and PostgreSQL mTLS remain tracked at the platform level outside Feature 013 (aligned with Feature 012 and Feature #7 JWT/NHI hardening).
   - `TODO(security)`: Automated archive TTL expiration, archive pruning, and signing key rotation / external CA PKI are explicitly out of scope per `spec.md` Assumptions.
8. **Verification Plan**:
   - Static checks asserting zero `ImportError`/`*_AVAILABLE` in `src/` and zero `innerHTML`/`alert()`/`confirm()` in `src/dashboard/js/replay.js`.
   - Hermetic `pytest` suite covering `401`/`403`/`404`/`422`/`503` error paths, cross-project IDOR isolation, SQL/DuckDB parameterization, zip-slip/symlink/tamper rejection, and out-of-band Ed25519 verification.
   - Live Playwright + offline CLI verification (`quickstart.md`).

## Complexity Tracking

Zero Constitution Check violations exist. Reusing `src/uservice/analytics/`, `CorridorFacade`, `ThreatFacade`, and `cryptography`/`duckdb`/`pyarrow` already present in `pyproject.toml` avoids introducing new infrastructure, external services, or architectural deviations.

## LTV Node Point Alignment & Governance

- **Cynefin Domain Assessment**: Classified as **Complicated** (`ISC_Evolution_2026_11`, logged in `ltv_database.db` via `scripts/update_cone_2026_11.py` using `.agents/skills/cynefin-domain-assessor/scripts/assess_domain.py`).
- **Aligned LTV Path & Node Point**: Implements `Common_Operational_Picture_AAR_Replay` (`aligned`) converging on `Shared_Operational_Picture` (`Q4 2027`) and advances regulatory tamper-evident auditability (`EU_AI_Act` gate).
- **Architecture Review Gate**: During implementation, invoke `.agents/agents/uservice-arch-reviewer` against all modified/added modules under `src/uservice/`, `src/dashboard/`, and `scripts/` to verify strict `Router → Facade → Operations → Storage` layering, RBAC/IDOR enforcement, and Constitution VI/VII compliance.

## Architecture Review & Verification Log (T046–T049)

- **T047 (`uservice-arch-reviewer`)**: Completed dual review passes (Frontend/Security + Backend Architecture) and remediated all findings:
  - Frontend & CLI security: Added Replay isolation guards in `src/dashboard/js/corridor.js`, `map.js`, `replay.js`, and `main.js` (including post-`await` mode checks, disabled corridor override actions in Replay, `created_at` decision filtering, stale snapshot `revokeObjectURL`, and pending HITL restoration on Live return); hardened `scripts/generate_aar_signing_key.py` with atomic `0o600`/`O_NOFOLLOW` writes and `is_relative_to`; hardened `bundle_verifier.py` (`max_bytes > 0`, DOS directory bit check `(external_attr & 0x10) != 0`, handling `NotImplementedError`/`zlib.error`/`EOFError`); sanitized downloaded ZIP filename in `api.js`.
  - Backend layering & IDOR security: Added `DomainFacade.assert_project_access()` across analytics, HITL, SMEAC, and corridor facades; added `PROJECT_SLUG_RE` validation on `AarQueryRequest` & `AarBundleExportRequest`; added per-project archival status tracking & extracted `query_archival_status_db()` in `event_compactor.py`; added pagination keys to empty track returns in `duckdb_runner.py`; enforced project-prefix validation on snapshot S3 keys and extracted `record_bundle_export_audit()` (`session.flush()`) in `bundle_exporter.py`; removed `read_user` scope forgery in `smeac.py` and propagated `order_id`/`project_id`/`swarm_id` into workflow commands (`process.py`); extracted `HitlFacade.record_detection_hitl_request()` out of `main.py` (`hitl.py`, `main.py`); guarded null `OPTIONAL MATCH` rows and `project_id` scoping in `correlator.py`.
- **T046 (Static Security & Constitution VI/VII)**: Verified zero `_AVAILABLE` / `except ImportError` patterns in `src/`; zero `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`document.write`/`eval()`/`alert()`/`confirm()`/`prompt()` in `src/dashboard/index.html` and modified JS (`api.js`, `map.js`, `corridor.js`, `replay.js`, `main.js`); `node --check` passed on all modified JS files and `tests/e2e/prod_aar_replay.spec.js`; `.venv/bin/python -m compileall -q` passed across all modified Python modules and scripts (note: `.venv/bin/ruff` is not installed in `.venv`).
- **T048 (Hermetic Regression & CLI Verification)**: Post-remediation `.venv/bin/pytest tests/unit/ tests/contract/ -v` passed **69 passed in 9.07s** (including `test_partition_pruning_skips_old_days_via_list_prefixes`); `scripts/generate_aar_signing_key.py` generated `0600` private PEM and `0644` public PEM with SHA-256 fingerprint (`b557396d3c1983fe0924cd1ebd8ccda5832892416653c471c0ac033260b2e038`); `scripts/verify_audit_bundle.py --json` offline exit codes (`0` unmodified, `1` tampered, `2` usage/IO error) verified via `test_bundle_export_endpoint_and_offline_cli_exit_codes`.
- **T049 (Live Docker Compose + Playwright E2E — PASSED)**:
  - Stopped colliding `artemis-*` containers (`artemis-mosquitto`, `artemis-minio`, `artemis-memgraph`, `artemis-temporal-ui`, `artemis-temporal`), generated `config/keys/aar-ed25519-v1.{private,public}.pem`, wired `AAR_SIGNING_PRIVATE_KEY_PEM` + `AAR_SIGNING_KEY_ID` into `.env`, and verified `MissionBundleExporter._load_signing_key()` inside `isc_backend`.
  - Built and started all **10/10 Docker Compose services** (`isc_postgres`, `pmdl_mosquitto`, `pmdl_minio`, `pmdl_memgraph`, `isc_temporal`, `isc_backend`, `isc_dashboard`, `isc_virtual_cam`, `isc_edge`, `autonomous_drone_env`), confirming PX4 SITL `Ready for takeoff!`, MAVSDK connection (`udp://:14540`), and HTTP `200` on `:8000`, `:8080`, `:8090`, and `:8091`.
  - Fixed live MinIO recursive listing `ReadTimeoutError` during `query_type="windows"` by adding S3 delimiter partition pruning (`MinioStore.list_prefixes()`, `DuckdbAarRunner._discover_partition_keys()` in `minio_store.py` & `duckdb_runner.py`, reducing live `windows` query latency to `0.37 s` across 19,328 recent events) and sequencing `discoverWindows` in `replay.js`.
  - Live zero-mock `npx playwright test tests/e2e/prod_aar_replay.spec.js --reporter=list` passed: **`1 passed (25.2s)`** (test case `24.5s`, exercising live PX4 arm/takeoff + SMEAC strike + HITL approval, Replay window auto-discovery, `< 250 ms` scrub update latency, evidence/lineage inspection, signed mission ZIP download, and offline `scripts/verify_audit_bundle.py` pass on unmodified bundle + exit `1` on tampered bundle).
