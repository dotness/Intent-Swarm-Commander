# Deep dive: features 2, 4, 6, 8

Companion to [next_features_roadmap.md](next_features_roadmap.md). Each section starts from what the code already does, so the scope is the delta and not a rewrite.

---

## #2 Verified Intent Gate

**Cone link:** `NSVIF_Constraint_Satisfaction`, `Verification_as_a_Service_MCP` → node `Verified_Intent_Execution_Gate`.

### Current state
- `verify_command()` in `swarm/operations/swarm_agents.py` is a deterministic Python checker. It covers altitude, duration, drone count and geofence (point-in-polygon on the target only), and it takes `restricted_zones` from the caller.
- `safety_check_activity` is **defined twice with the same Temporal activity name**. One copy is in `smeac/operations/process.py` and only checks altitude 0–500 m. The other is in `smeac/operations/safety_activity.py` and calls `verify_command`. Which one runs depends on registration order in `main.py`. This is a latent bug that should be fixed first.
- Corridor survey orders carry no coordinates, so a geofence check on `target_area` does not apply to them.

### Target design
```mermaid
flowchart LR
    LLM["Gemini parses SMEAC to commands"]
    NORM["Normalise to typed Command IR"]
    GATE["Verification gate (Z3 constraints)"]
    HITL["HITL / policy engine"]
    DISP["Dispatch to edge"]
    REJ["Reject with violation proof + remediation"]
    LLM --> NORM --> GATE
    GATE -->|"sat"| HITL --> DISP
    GATE -->|"unsat + unsat core"| REJ
```
1. **Command IR.** One Pydantic model for every command kind: waypoint mission, survey, hold, return. The LLM output is parsed into it and nothing downstream reads free text.
2. **Constraint set as data.** Rules are declarative and versioned: altitude band, max range from home, battery and endurance (speed × distance + reserve), per-drone separation, zone and altitude-band intersection for the **whole path** (segments, not just endpoints), and the survey bound (`requested_distance_m ≤ limit`).
3. **Solver.** Start with Z3 over linear arithmetic. Polygon-segment intersection can be pre-computed geometrically and passed to Z3 as booleans, so the solver stays decidable and fast.
4. **Proof artifact.** On *unsat* the gate returns the **unsat core**, meaning the minimal conflicting rules. These map directly to `Violation` objects and to operator-readable remediation. On *sat* it stores a signed record (rule-set hash, IR hash) in the audit trail. That record is the seed for `Proof_Carrying_Intent`.
5. **MCP exposure (phase 2).** The same gate is a `verify_command` MCP tool, so other agents can ask before proposing.

### Increments
| Step | Deliverable | Test |
|---|---|---|
| 0 | Remove the duplicate activity and use a single gate activity | Unit: only one registration |
| 1 | Command IR + rule registry, port existing checks | Existing `verify_command` tests pass unchanged |
| 2 | Path-level geofence and endurance model | Property-based tests (Hypothesis): no accepted command ever violates a rule |
| 3 | Z3 backend + unsat-core to Violation mapping | Adversarial prompt set (the LLM tries to sneak in 600 m) |
| 4 | Audit record in Postgres and the lake | E2E: rejected order visible in the dashboard with reasons |

### Risks and decisions
- Do not let the LLM write the constraints. Rules are human-authored and the LLM only fills IR fields. This follows the false cone `LLM_Self_Reflection_for_Verification`.
- Avoid the `Over_Conservative_Constraint_Enforcement` trap. Severity levels (`warn` / `needs-approval` / `block`) feed the policy engine (#3).
- The constitution forbids fallbacks (Principle VII). If Z3 is unavailable the gate fails closed and does not skip the check.
- **Size:** M (about 1.5 weeks). **Depends on:** nothing. **Unblocks:** #3, #8.

---

## #4 After-Action Review & Replay UI

**Cone link:** `Common_Operational_Picture_AAR_Replay` → node `Shared_Operational_Picture`.

### Current state
- The backend exists: `GET/POST /analytics/aar` runs DuckDB over MinIO Parquet partitions with filters (swarm, drone, time range) and `query_type`. Detection snapshots are served by `/analytics/detections/{id}/snapshot`.
- The dashboard has an AAR panel (select + "Query AAR" button) that shows query results.
- Corridor surveys persist `discovered_path` and `CorridorSnapshot` rows with pose, confidence and snapshot URI.
- Missing: a time axis, map playback, and joining of **telemetry + detections + approvals + commands** into one timeline.

### Target
A **Replay** tab with a timeline scrubber, playback speed and layers:
- Drone tracks on the existing map, interpolated between telemetry samples.
- Detection markers that open the snapshot, with target lineage from `/targets/{id}/lineage`.
- HITL events (requested, approved, rejected, timed out) plus operator id.
- Order and command events, including gate verdicts from #2.
- Corridor survey overlay showing path, snapshots and unexplored branches.

### Design
- **New query types** on the existing endpoint instead of a new service: `timeline` (merged ordered events) and `track` (downsampled positions, for example 1 Hz via `time_bucket`). This keeps the DDD layout (`analytics/operations/duckdb_runner.py`).
- **Event unification.** Write approvals, commands and verdicts to the lake as Parquet partitions (`events/…`), not only Postgres. DuckDB then joins everything in one query. This is the only real data-model change.
- **Streaming to the browser.** Paginate by time window. Prefetch the next window while playing, with a limit of about 20k rows per call, matching the current cap.
- **Signed export.** Export a mission bundle (JSON + Parquet + snapshot manifest) with a SHA-256 manifest signed by the backend key. This is the tamper-evident audit trail the EU AI Act gate needs.

### Increments
1. `track` query + map playback of a single drone.
2. `timeline` query, with detections and HITL events on the scrubber.
3. Command, gate-verdict and corridor overlays.
4. Signed bundle export and a CLI verifier.

### Acceptance (E2E, Playwright)
Run the existing fly-and-detect scenario, open Replay, scrub to the detection time, and assert that the marker, snapshot and approval entry appear, and that the exported bundle verifies.

**Size:** M. **Depends on:** none for steps 1–2; #2 for verdicts. **Risk:** clock skew between edge and backend timestamps, so use the ingest time as a secondary key and show both.

---

## #6 Multi-Drone Corridor Map Merge

**Cone link:** `Collaborative_SLAM_Map_Merging` (hypothetical) → `Shared_Operational_Picture`.

### Current state
- Each `CorridorSurvey` stores `discovered_path`, `structural_features` and `unexplored_branches`.
- `CorridorSnapshot` poses are **relative to the survey origin** (`rel_x_m`, `rel_y_m`, `rel_z_m`, `heading_deg`). `origin_pose` is a separate JSONB.
- Surveys are single-lead-scout. Other drones are only in `staging_hold_drone_ids`.
- No shared map exists, so a second order for the same corridor starts from zero knowledge.

### Problem decomposition
1. **Frame alignment.** Two surveys have different origins. A shared frame needs a transform (SE(2) plus altitude offset) between them.
2. **Data association.** Which features in survey B are the same as in A?
3. **Fusion and storage.** Combine into one graph that route planning can query.
4. **Decentralisation** (later). Real collaborative SLAM runs peer-to-peer on the drones. Start centralised on the backend and treat decentralisation as a later track.

### Staged approach (probe before commit, Complex domain)
| Stage | What | Success criterion |
|---|---|---|
| A | **Topological map in Memgraph.** Nodes are `Junction`, `Segment` and `Feature`. Edges carry length, width and height ranges, confidence, `surveyed_at` and `survey_id`. The relative metric pose is stored as an attribute. | A survey becomes a graph; re-querying returns the same path |
| B | **Anchor-based alignment.** Align surveys by shared start anchors (same takeoff pad or GPS origin from `origin_pose`) and by matching `structural_tags` and width/height signatures. Compute a 2D rigid transform by least squares over matched features. | Two SITL runs of the same corridor from different starts merge within about 0.5 m |
| C | **Confidence fusion.** Per-segment Bayesian update (open/blocked), with time decay so stale observations lose weight. Conflicts (A says open, B says blocked) create `Contested` edges that trigger a re-survey. | Blocked-after-open scenario flagged |
| D | **Planner use.** Corridor orders become "go to feature X via known map", with unexplored branches prioritised for new scouts. A frontier-assignment step allocates branches to different drones. | Two drones explore different branches without overlap |
| E | **Peer-to-peer (research).** Drones exchange compressed submaps over the mesh. | Deferred, tied to `Mesh_Comms_Relay_Behaviour` |

### Design notes
- Keep it in the `corridor` microservice (new operation `map_merge.py`). Memgraph access goes through the existing `threat/operations/graph_client.py` pattern, or a shared client extracted from it.
- Coordinates: introduce an explicit `frame_id` and `T_world_from_frame` on each survey. Never mix relative and absolute poses without a transform.
- Visual loop-closure with learned features is out of scope until stage E. Structural-tag matching is cheap and good enough for simulated corridors.
- Dashboard: reuse `corridor.js` to draw the merged map, with per-segment confidence colouring.

### Risks
- Real-world drift: SITL has perfect odometry, so alignment will look better than it is. Add noise injection to the simulation from day one.
- Over-promising "SLAM". Name the feature "corridor map memory" until real loop closure exists.

**Size:** L (stages A–C about 3 weeks; D later). **Depends on:** none, but #4 helps visualise it.

---

## #8 Dynamic Threat Zones into the Planner

**Cone link:** `UAS_Knowledge_Graph_Runtime`, `SORA25_Ontology_Formalization`.

### Current state
- `config/restricted_zones.json` holds one static polygon.
- A `threat` microservice already exists with `POST /threats`, `GET /threats`, `PATCH /threats/{id}/deactivate`, a correlator and a Memgraph client, so threat zones are already created and stored dynamically.
- `check_geofencing` takes `restricted_zones` from the caller. In the codebase I found no caller that fetches live zones from the threat service, so the live KG and the safety check appear disconnected. Verify this with a trace before starting.
- The geofence checks only the target point. The route and the corridor flight are not checked.

### Target
Live zones in Memgraph are the single source of truth. Every plan is checked against them at order time **and** continuously during flight.

```mermaid
flowchart LR
    SRC["Zone sources: operator, detections, OSINT feed"]
    KG["Memgraph threat graph"]
    SNAP["Zone snapshot (versioned, hashed)"]
    GATE["Verification gate (#2)"]
    EDGE["Edge geofence cache"]
    SRC --> KG --> SNAP
    SNAP --> GATE
    SNAP -->|"MQTT retained topic"| EDGE
```

### Components
1. **Zone provider port** (`ZoneProvider`) in the safety layer, with one adapter reading Memgraph. Production uses only this adapter. No JSON-file fallback; the static file is removed and its zone is seeded into the graph.
2. **Zone model.** Type (no-fly, SAM envelope, jammer radius, radar, restricted-by-time), a 2D polygon or a circle with radius, floor and ceiling, validity window, source and confidence, and a `severity` of `block` or `needs-approval`.
3. **Snapshot versioning.** The gate evaluates against an immutable snapshot with a version and hash. The audit record stores the hash, so "what did the system know when it approved?" is answerable (links to #4).
4. **Path-level checks.** Segment–polygon intersection, altitude-band overlap and safety buffers, using a library such as Shapely.
5. **Edge enforcement.** Publish the active snapshot on a retained MQTT topic. The edge caches it and enforces it locally. This is the DDIL requirement from #1: an in-flight drone must not enter a zone created after dispatch, even with the link down. New zones during flight trigger a re-plan or hold, with HITL on the effects.
6. **Correlation with detections.** The existing correlator can propose a zone (for example a detected radar or SAM) as a *candidate* that the operator confirms. A detection never creates a blocking zone without human review.

### Increments
1. Wire the gate to the threat service via `ZoneProvider`, remove the JSON file, seed the graph.
2. Path-level and altitude-band checks, plus buffers.
3. Versioned snapshots in the audit record.
4. MQTT retained snapshot, with edge cache and local enforcement.
5. Candidate-zone workflow from detections.

### Tests
- Contract test: creating a zone via `POST /threats` changes the gate verdict on the next order.
- Property test: a segment crossing any active zone is never accepted.
- SITL E2E: create a zone mid-flight and verify that the drone holds or diverts, with the backend link blocked.

### Risks
- Stale or poisoned zone data. Record the source and confidence, require operator confirmation for blocking zones from automated sources, and use time-to-live on each zone.
- Latency on large graphs. Cache the snapshot with a version check and avoid a graph query per command.

**Size:** M. **Depends on:** #2 for the gate. **Unblocks:** #1 edge enforcement and the SORA ontology work.

---

## Suggested order across these four
1. **#2 step 0**: remove the duplicate `safety_check_activity` (small and urgent).
2. **#2** → **#8**: the gate comes first, then it consumes live zones.
3. **#4 steps 1–2** can run in parallel, since it only reads data.
4. **#6 stage A–B**: the probe after the safety spine is in place.
