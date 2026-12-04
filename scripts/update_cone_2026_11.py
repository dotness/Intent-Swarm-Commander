"""One-off LTV cone update (2026-11-21): reconcile built features + researched evolution.
Uses the sanctioned skill scripts only (no direct DB writes)."""
import json
import subprocess

SK = ".agents/skills"
CONE = f"{SK}/ltv-cone-manager/scripts/manage_cone.py"
NODE = f"{SK}/node-point-adder/scripts/add_node.py"
FALSE = f"{SK}/false-cone-detector/scripts/log_false_cone.py"
CYN = f"{SK}/cynefin-domain-assessor/scripts/assess_domain.py"


def run(script, *args):
    r = subprocess.run(["python3", script, *args], capture_output=True, text=True)
    print(r.stdout.strip()[-200:], r.stderr.strip()[-200:])


def path(name, desc, status, meta):
    run(CONE, "--action", "add_path", "--name", name, "--description", desc,
        "--status", status, "--metadata", json.dumps(meta))


def node(name, ts, desc, meta):
    run(NODE, "--action", "add_node", "--name", name, "--timestamp", ts,
        "--description", desc, "--metadata", json.dumps(meta))


run(CYN, "--action", "log_assessment", "--name", "ISC_Evolution_2026_11",
    "--domain", "Complicated",
    "--reason", "Core stack is built and tested; remaining work (edge autonomy, DDIL, protocol gateways) "
    "has knowable cause-effect with expert analysis. Swarm-emergent/VLA parts are Complex and use Probe-Sense-Respond (PoC).")

# ---- Vision ----
run(CONE, "--action", "set_vision",
    "--as_is",
    "v0.2.0 (Nov 2026): SMEAC->Gemini LLM agent->Temporal workflows->PX4 SITL multi-drone flight; MQTT telemetry bus + PMDL lakehouse "
    "(Mosquitto/MinIO/DuckDB/Memgraph); edge YOLO-E vision, edge-autonomous obstacle bypass, coordinate-free corridor survey; "
    "HITL (incl. multi-drone vision HITL); JWT/RBAC; single-path production (no fallbacks); Playwright E2E. "
    "Gaps: no formal verification gate, no DDIL/GPS-denied degraded autonomy, centralized orchestrator, no peer-to-peer swarm, MCP gateway not yet real, no replay/AAR UI.",
    "--to_be",
    "Intent Driven Swarm Commander: a sovereign, formally verified, human-on-the-loop C2 for heterogeneous swarms, operating through DDIL/EW conditions "
    "(edge-autonomous with graceful degradation, collaborative mapping, mesh relay), exposed via MCP/A2A governed gateways, with proof-carrying intents, "
    "a lakehouse-backed common operational picture, and auditable AAR.")

# ---- Reconcile: built since last update (aligned = delivered/validated direction) ----
path("PMDL_C4ISR_Lakehouse_Integration",
     "DELIVERED (spec 005/007): MQTT telemetry ingest, MinIO/Parquet, DuckDB analytics, Memgraph KG, PMDL naming alignment. Realises UAS_Knowledge_Graph_Runtime foundation.",
     "aligned", {"state": "built", "specs": ["005", "007"], "feeds": "UAS_Knowledge_Graph_Runtime"})
path("Single_Path_Production_No_Fallbacks",
     "DELIVERED (spec 002/006): mocks replaced, fallback logic removed per Constitution VII. Aligns with false cone Conditional_Library_And_Runtime_Fallbacks.",
     "aligned", {"state": "built", "specs": ["002", "006"]})
path("Headless_SITL_Fly_And_Detect",
     "DELIVERED (spec 008/009): headless PX4 SITL flight + fly-and-detect YOLO-E E2E in docker simulation.",
     "aligned", {"state": "built", "specs": ["008", "009"]})
path("Multi_Drone_Vision_HITL",
     "DELIVERED (spec 010): detections routed to operator approval across multiple drones. Partial realisation of HITL_Elicitation_API_Critical_Actions / Policy_as_Code_HITL_Enforcement.",
     "aligned", {"state": "built", "specs": ["010"]})
path("Edge_Autonomous_Obstacle_Avoidance",
     "DELIVERED (spec 011): on-drone obstacle detection, target matching, lateral bypass without round-trip to cloud. First step to degraded autonomy.",
     "aligned", {"state": "built", "specs": ["011"], "next": "DDIL_Degraded_Autonomy_Modes"})
path("Adaptive_Corridor_Path_Discovery",
     "DELIVERED (spec 012): coordinate-free survey orders, 360 look-around, edge corridor analyzer, gradual discovery, return directive.",
     "aligned", {"state": "built", "specs": ["012"], "next": "Collaborative_SLAM_Map_Merging"})

# ---- New researched paths (hypothetical until validated) ----
path("DDIL_Degraded_Autonomy_Modes",
     "Explicit link-state machine (supervised -> degraded -> failsafe) with pre-consensus mission parameters executed on edge when C2 link lost; replay of buffered telemetry on reconnect.",
     "aligned", {"parent_node": "Edge_Autonomy_DDIL", "timeline": "Q1-Q2 2027", "source": "swarmdefense.com / DDIL research"})
path("Human_On_The_Loop_Governance",
     "Shift from per-action HITL to supervisory veto with policy-as-code; humans mandatorily authorise only irreversible/lethal-adjacent phases (extends EU_AI_Act gate).",
     "aligned", {"parent_node": "Edge_Autonomy_DDIL", "timeline": "Q2 2027"})
path("GPS_Denied_Cooperative_Localization",
     "Relative peer sensing + IMU/visual odometry fusion so swarm retains cohesion under jamming/spoofing; GNSS-trust scoring feeds the supervisor.",
     "hypothetical", {"parent_node": "Edge_Autonomy_DDIL", "timeline": "2027", "source": "MDPI/engrxiv"})
path("Collaborative_SLAM_Map_Merging",
     "Decentralised visual cooperative SLAM; corridor surveys from several drones merged into a shared map stored in Memgraph/lakehouse.",
     "hypothetical", {"parent_node": "Shared_Operational_Picture", "timeline": "2027-2028", "source": "DVM-SLAM"})
path("Mesh_Comms_Relay_Behaviour",
     "MANET awareness: drones reposition as relays when links degrade; link-quality in telemetry; relay tasks in planner.",
     "hypothetical", {"parent_node": "Edge_Autonomy_DDIL", "timeline": "2027-2028"})
path("Onboard_LLM_Task_Negotiation",
     "Small on-edge LLM/planner allocating roles by payload/battery via peer broadcast; ground LLM becomes intent translator only. Must pass NSVIF/Z3 gate.",
     "hypothetical", {"parent_node": "Edge_Autonomy_DDIL", "timeline": "2028", "risk": "verification of non-deterministic planner"})
path("VLA_Aerial_Control_Research_Track",
     "Vision-Language-Action policies (flow-matching action chunks) as research probe for grounded commands like 'locate the blue vehicle'. Probe-Sense-Respond only; simulated first.",
     "hypothetical", {"parent_node": "Shared_Operational_Picture", "timeline": "2028+", "domain": "Complex"})
path("MCP_Stateless_Core_Tasks_Elicitation",
     "Adopt 2026 stateless MCP (server/discover, per-request _meta), Tasks for long missions, Elicitation as HITL transport. Wrap flight/vision/KG services as MCP tools.",
     "aligned", {"parent_node": "MCP_Integration_Standard", "timeline": "Q1-Q2 2027", "source": "modelcontextprotocol.io"})
path("A2A_Agent_Cards_Federation",
     "A2A Agent Cards/Tasks for delegation between ISC, PMDL ADK agents and partner C2 (coalition federation). MCP=tools, A2A=agents.",
     "hypothetical", {"parent_node": "MCP_Integration_Standard", "timeline": "2027"})
path("Tactical_Protocol_Gateway_STANAG_Sparkplug",
     "Adapter layer exposing MAVLink/MQTT-Sparkplug (and STANAG 4586 DLM subset) as typed tools; Sparkplug birth/death for asset presence.",
     "hypothetical", {"parent_node": "Shared_Operational_Picture", "timeline": "2027-2028"})
path("Common_Operational_Picture_AAR_Replay",
     "Dashboard COP + DuckDB-backed After-Action Review replay of flights, detections, approvals, with signed audit trail.",
     "aligned", {"parent_node": "Shared_Operational_Picture", "timeline": "Q1 2027"})
path("Heterogeneous_Fleet_UGV_UAV",
     "Capability-based asset model (thermal/optical payload, UGV) enabling mixed fleet tasking.",
     "hypothetical", {"parent_node": "Shared_Operational_Picture", "timeline": "2028"})

# ---- New nodes ----
node("Edge_Autonomy_DDIL", "Q2 2027",
     "Swarm completes a mission and returns safely with C2 link severed; behaviour verified in SITL fault injection.",
     {"requires": ["Edge_Autonomous_Obstacle_Avoidance", "DDIL_Degraded_Autonomy_Modes"]})
node("Shared_Operational_Picture", "Q4 2027",
     "Multi-drone, multi-source fused map/COP in lakehouse + KG with replay.",
     {"requires": ["PMDL_C4ISR_Lakehouse_Integration", "Adaptive_Corridor_Path_Discovery"]})
node("Verified_Intent_Execution_Gate", "Q3 2027",
     "Every SMEAC-derived command passes Z3/NSVIF check before dispatch (feature 3 of backlog).",
     {"requires": ["NSVIF_Constraint_Satisfaction", "Verification_as_a_Service_MCP"]})
node("Federated_Interoperable_C2", "2028",
     "ISC interoperates via MCP + A2A + STANAG/Sparkplug adapters with partner systems.",
     {"requires": ["A2A_Agent_Cards_Federation", "Tactical_Protocol_Gateway_STANAG_Sparkplug"]})

# ---- False cones ----
run(FALSE, "--action", "log_cone", "--name", "Cloud_LLM_In_The_Flight_Loop",
    "--reason", "Routing each flight decision through a remote LLM breaks under DDIL/EW; research and spec 011/012 show edge-local autonomy is required. Use LLM at intent level only.")
run(FALSE, "--action", "log_cone", "--name", "End_To_End_VLA_Replacing_Safety_Stack",
    "--reason", "VLA models are promising but unverifiable today; replacing CBF/verification gate with a learned policy conflicts with Proof_Carrying_Intent. Research track only.")
run(FALSE, "--action", "log_cone", "--name", "Per_Action_HITL_For_Swarm_Tactics",
    "--reason", "Human approval of every sub-action cannot work at machine speed under EW; human-on-the-loop with structural policy gates is the viable model.")
