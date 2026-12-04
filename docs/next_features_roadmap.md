# ISC – LTV Cone Update & 10 Next Features (2026-11-21)

## 1. Cone reconciliation (built since last update, 2026-11-15)

| Delivered (spec) | Cone path | Effect |
|---|---|---|
| PMDL C4ISR lakehouse, MQTT bus, Memgraph (005, 007) | `PMDL_C4ISR_Lakehouse_Integration` | Foundation for `UAS_Knowledge_Graph_Runtime` |
| Mocks removed, no fallbacks (002, 006) | `Single_Path_Production_No_Fallbacks` | Consistent with existing false cone |
| Headless SITL + fly-and-detect (008, 009) | `Headless_SITL_Fly_And_Detect` | Reproducible sim validation |
| Multi-drone vision HITL (010) | `Multi_Drone_Vision_HITL` | Partial `HITL_Elicitation_API` |
| Edge obstacle avoidance (011) | `Edge_Autonomous_Obstacle_Avoidance` | First step to degraded autonomy |
| Corridor path discovery (012) | `Adaptive_Corridor_Path_Discovery` | Coordinate-free, edge-led exploration |

Cynefin: logged **Complicated** (cone operations valid); VLA/swarm-emergent parts are **Complex** → Probe-Sense-Respond PoCs only.

## 2. Research findings → new TO-BE

**New TO-BE:** a sovereign, formally verified, *human-on-the-loop* C2 that keeps working through DDIL/EW (edge autonomy + graceful degradation, collaborative mapping, mesh relay), exposed through MCP/A2A gateways, with proof-carrying intents, a lakehouse-backed COP and auditable AAR.

Research themes: VLA models for aerial control; GPS-denied cooperative localization; decentralized collaborative SLAM; onboard LLM task negotiation; stateless MCP core (Tasks, Elicitation) + A2A Agent Cards; MAVLink/Sparkplug/STANAG bridges; MANET relays; human-on-the-loop governance.

**New nodes:** `Edge_Autonomy_DDIL` (Q2 2027), `Verified_Intent_Execution_Gate` (Q3 2027), `Shared_Operational_Picture` (Q4 2027), `Federated_Interoperable_C2` (2028).

**New paths:** `DDIL_Degraded_Autonomy_Modes`, `Human_On_The_Loop_Governance`, `MCP_Stateless_Core_Tasks_Elicitation`, `Common_Operational_Picture_AAR_Replay` (aligned); `GPS_Denied_Cooperative_Localization`, `Collaborative_SLAM_Map_Merging`, `Mesh_Comms_Relay_Behaviour`, `Onboard_LLM_Task_Negotiation`, `VLA_Aerial_Control_Research_Track`, `A2A_Agent_Cards_Federation`, `Tactical_Protocol_Gateway_STANAG_Sparkplug`, `Heterogeneous_Fleet_UGV_UAV` (hypothetical).

**New false cones:** cloud LLM in the flight loop; end-to-end VLA replacing the safety stack; per-action HITL for swarm tactics.

```mermaid
flowchart LR
    ASIS["AS-IS v0.2.0: edge avoidance + corridor + lakehouse"]
    N1["Edge_Autonomy_DDIL (Q2 2027)"]
    N2["Verified_Intent_Execution_Gate (Q3 2027)"]
    N3["Shared_Operational_Picture (Q4 2027)"]
    N4["Federated_Interoperable_C2 (2028)"]
    TOBE["TO-BE: verified, DDIL-resilient, federated C2"]
    ASIS --> N1 --> N2 --> N3 --> N4 --> TOBE
```

## 3. Ten next features (priority order)

| # | Feature | Cone link | Why / scope | Size |
|---|---|---|---|---|
| 1 | **Link-state machine & DDIL degraded autonomy** | `DDIL_Degraded_Autonomy_Modes` → `Edge_Autonomy_DDIL` | Supervised/degraded/failsafe modes on the edge; pre-agreed mission params; telemetry buffering and replay on reconnect; SITL link-loss fault injection. Builds directly on specs 011/012. | M |
| 2 | **Verified Intent Gate (Z3 / constraint check)** | `NSVIF_Constraint_Satisfaction`, `Verification_as_a_Service_MCP` | Parsed SMEAC commands checked against geofence/altitude/battery constraints by a deterministic solver before dispatch. LLM never self-verifies. | M |
| 3 | **Human-on-the-loop policy engine** | `Human_On_The_Loop_Governance`, `Policy_as_Code_HITL_Enforcement` | Policy-as-code decides which actions need approval (irreversible ones always); supervisory veto window for the rest; replaces ad-hoc HITL triggers. | M |
| 4 | **After-Action Review & replay UI** | `Common_Operational_Picture_AAR_Replay` | DuckDB over the Parquet lake: scrub timeline of flights, detections, approvals; exportable signed audit log. Mostly integration of existing data. | M |
| 5 | **MCP tool layer (stateless core)** | `MCP_Stateless_Core_Tasks_Elicitation` | Expose flight, vision, KG and corridor services as MCP tools; long missions as MCP Tasks; HITL via Elicitation; scope-based RBAC. | L |
| 6 | **Multi-drone corridor map merge** | `Collaborative_SLAM_Map_Merging` | Merge corridor surveys from several drones into one Memgraph map; reuse for subsequent routing (probe in SITL first). | L |
| 7 | **Real identity & JWT/NHI hardening** | `OAuth21_NHI_Identity`, `JIT_Ephemeral_Agent_Identity` | Remove remaining placeholder tokens (see `todo/`), short-lived per-drone/agent credentials, signed edge→backend messages. | M |
| 8 | **Dynamic threat zones in KG → planner** | `UAS_Knowledge_Graph_Runtime`, `SORA25_Ontology_Formalization` | Replace `restricted_zones.json` with live Memgraph threat envelopes feeding route validation and the gate (#2). | M |
| 9 | **GNSS-trust & GPS-denied localization probe** | `GPS_Denied_Cooperative_Localization` | Spoof/jam detection score and visual-inertial fallback in SITL; feeds degraded-mode transitions (#1). Complex domain → PoC. | L |
| 10 | **Protocol gateway + A2A card (interop PoC)** | `Tactical_Protocol_Gateway_STANAG_Sparkplug`, `A2A_Agent_Cards_Federation` | MAVLink/Sparkplug adapter as typed tools and an A2A Agent Card for ISC/PMDL agent delegation; STANAG 4586 subset as stretch. | L |

**Suggested sequencing:** 1 → 2 → 3 (safety spine), in parallel 4 and 7; then 5 → 8; probes 6, 9, 10 after the first node is reached. Deferred research (no feature yet): onboard LLM negotiation, VLA track, mesh relay behaviour, heterogeneous UGV fleet.

> Cone updates were applied with [update_cone_2026_11.py](file:///home/remi/Projects/Intent-Swarm-Commander/scripts/update_cone_2026_11.py) through the standard skill scripts.
