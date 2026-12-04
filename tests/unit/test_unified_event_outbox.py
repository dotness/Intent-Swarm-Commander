"""Hermetic unit tests for AnalyticsEventOutbox, UnifiedEventCompactor, and HITL outbox/timeout."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.uservice.analytics.models.storage.outbox import AnalyticsEventOutbox
from src.uservice.analytics.operations.event_compactor import (
    UnifiedEventCompactor,
    enqueue_outbox_event,
    read_events_parquet_bytes,
)
from src.uservice.analytics.operations.minio_store import MinioStore
from src.uservice.hitl.facade.hitl import HitlFacade
from src.uservice.hitl.models.storage.decision import HitlDecision


@pytest.mark.asyncio
async def test_compactor_interval_bounds_and_flush_to_hive_parquet(
    sqlite_db_session,
    local_minio_store: MinioStore,
):
    await local_minio_store.ensure_buckets()
    session_factory = async_sessionmaker(bind=sqlite_db_session.bind, expire_on_commit=False)

    with pytest.raises(ValueError):
        UnifiedEventCompactor(session_factory=session_factory, minio_store=local_minio_store, flush_interval_s=3.0)
    with pytest.raises(ValueError):
        UnifiedEventCompactor(session_factory=session_factory, minio_store=local_minio_store, flush_interval_s=20.0)

    t0 = datetime(2026, 11, 23, 12, 0, 0, tzinfo=timezone.utc)
    enqueue_outbox_event(
        sqlite_db_session,
        project_id="proj-outbox",
        swarm_id="swarm-1",
        drone_id="drone-1",
        category="hitl",
        event_type="hitl_requested",
        actor_id="system-vision",
        actor_type="system",
        summary="Approval requested for truck",
        source_ts=t0,
        ingest_ts=t0 + timedelta(seconds=1),
        command_id=str(uuid.uuid4()),
        detection_event_id=str(uuid.uuid4()),
        snapshot_uri="s3://tactical-snapshots/snap1.jpg",
        payload={"target_class": "truck", "confidence": 0.91},
    )
    enqueue_outbox_event(
        sqlite_db_session,
        project_id="proj-outbox",
        swarm_id=None,
        category="order",
        event_type="smeac_submitted",
        actor_id="cmdr-1",
        actor_type="commander",
        summary="Theater order submitted",
        source_ts=t0 + timedelta(seconds=2),
        ingest_ts=t0 + timedelta(seconds=2),
        order_id=str(uuid.uuid4()),
    )
    await sqlite_db_session.commit()

    compactor = UnifiedEventCompactor(
        session_factory=session_factory,
        minio_store=local_minio_store,
        flush_interval_s=10.0,
    )
    flushed = await compactor.flush(session=sqlite_db_session)
    assert flushed == 2

    rows_db = (await sqlite_db_session.execute(select(AnalyticsEventOutbox))).scalars().all()
    assert all(r.archived_at is not None for r in rows_db)

    keys = await local_minio_store.list_objects(MinioStore.PARQUET_BUCKET, prefix="projects/proj-outbox/events/")
    assert len(keys) == 2
    assert any("/events/dt=2026-11-23/swarm=swarm-1/" in k for k in keys)
    assert any("/events/dt=2026-11-23/swarm=theater/" in k for k in keys)

    parsed = []
    for k in keys:
        blob = await local_minio_store.get_object(MinioStore.PARQUET_BUCKET, k)
        parsed.extend(read_events_parquet_bytes(blob))
    assert len(parsed) == 2
    hitl_row = next(r for r in parsed if r["event_type"] == "hitl_requested")
    assert json.loads(hitl_row["payload_json"])["target_class"] == "truck"


@pytest.mark.asyncio
async def test_outbox_retains_rows_on_minio_outage_and_recovers(
    sqlite_db_session,
    local_s3_client,
    local_minio_store: MinioStore,
):
    await local_minio_store.ensure_buckets()
    session_factory = async_sessionmaker(bind=sqlite_db_session.bind, expire_on_commit=False)
    compactor = UnifiedEventCompactor(
        session_factory=session_factory,
        minio_store=local_minio_store,
        flush_interval_s=5.0,
    )

    old_ts = datetime.now(timezone.utc) - timedelta(seconds=45)
    enqueue_outbox_event(
        sqlite_db_session,
        project_id="proj-outage",
        swarm_id="swarm-outage",
        category="hitl",
        event_type="hitl_approved",
        actor_id="cmdr-alpha",
        actor_type="commander",
        summary="Approved engagement",
        source_ts=old_ts,
        ingest_ts=old_ts,
    )
    await sqlite_db_session.commit()

    # Simulate MinIO outage
    local_s3_client.unavailable = True
    flushed_fail = await compactor.flush(session=sqlite_db_session)
    assert flushed_fail == 0

    status_stalled = await compactor.get_archival_status(sqlite_db_session, project_id="proj-outage")
    assert status_stalled.pending_count == 1
    assert status_stalled.failed_count == 1
    assert status_stalled.consecutive_failures == 1
    assert status_stalled.stalled is True
    assert status_stalled.last_error

    row_after_fail = (await sqlite_db_session.execute(select(AnalyticsEventOutbox))).scalar_one()
    assert row_after_fail.archived_at is None
    assert row_after_fail.retry_count == 1

    # Recover MinIO -> flush succeeds with 0% drop
    local_s3_client.unavailable = False
    flushed_ok = await compactor.flush(session=sqlite_db_session)
    assert flushed_ok == 1

    status_ok = await compactor.get_archival_status(sqlite_db_session, project_id="proj-outage")
    assert status_ok.pending_count == 0
    assert status_ok.consecutive_failures == 0
    assert status_ok.stalled is False


@pytest.mark.asyncio
async def test_hitl_facade_emits_outbox_and_record_timeout(
    sqlite_db_session,
    in_memory_memgraph_client,
):
    user = {"sub": "cmdr-alpha", "scope": "hitl:decide hitl:read"}
    facade = HitlFacade(session=sqlite_db_session, user=user, graph_client=in_memory_memgraph_client)

    cmd_id = uuid.uuid4()
    req = await facade.create_hitl_request(
        command_id=cmd_id,
        action_summary="Inspect truck",
        timeout_seconds=60,
        project_id="proj-hitl",
        drone_id="drone-1",
    )
    dec_id = uuid.UUID(req["decision_id"])

    # Approve a second request to test submit_decision outbox
    req2 = await facade.create_hitl_request(
        command_id=uuid.uuid4(),
        action_summary="Confirm target",
        timeout_seconds=60,
        project_id="proj-hitl",
        drone_id="drone-2",
    )
    await facade.submit_decision(uuid.UUID(req2["decision_id"]), "approved", rationale="Clear LOS")

    # Timeout first request
    timeout_res = await facade.record_timeout(dec_id, reason="Operator unreachable")
    assert timeout_res["status"] == "decided"
    assert timeout_res["decision"] == "timed_out"
    assert timeout_res["timeout_triggered"] is True

    await sqlite_db_session.commit()

    dec_row = await sqlite_db_session.get(HitlDecision, dec_id)
    assert dec_row is not None
    assert dec_row.timeout_triggered is True
    assert dec_row.decision == "timed_out"

    outbox_rows = (
        await sqlite_db_session.execute(
            select(AnalyticsEventOutbox)
            .where(AnalyticsEventOutbox.project_id == "proj-hitl")
            .order_by(AnalyticsEventOutbox.ingest_ts.asc())
        )
    ).scalars().all()
    types = [r.event_type for r in outbox_rows]
    assert "hitl_requested" in types
    assert "hitl_approved" in types
    assert "hitl_timed_out" in types


@pytest.mark.asyncio
async def test_smeac_order_command_and_verdict_outbox_emissions(
    sqlite_db_session,
    in_memory_memgraph_client,
    monkeypatch,
):
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from src.uservice.smeac.facade.smeac import SmeacFacade
    from src.uservice.smeac.models.contract.schemas import SmeacOrderCreateRequest
    from src.uservice.smeac.operations import smeac_agents, process as smeac_process
    from src.uservice.smeac.operations.smeac_agents import SwarmCommandDTO, SmeacParseResult
    from src.uservice.swarm.models.storage.instance import SwarmInstance
    import src.uservice.database.engine as db_engine
    import src.uservice.operation.facade as op_facade

    swarm = SwarmInstance(
        id=uuid.uuid4(),
        project_id="proj-smeac",
        name="Alpha Swarm",
        drone_count=3,
        status="active",
        endpoint_url=None,
        created_by="cmdr-smeac",
    )
    sqlite_db_session.add(swarm)
    await sqlite_db_session.flush()

    async def _fake_parse(**kwargs):
        return SmeacParseResult(
            commands=[
                SwarmCommandDTO(
                    mission_type="recon",
                    formation_type="line",
                    target_area={"lat": 52.52, "lon": 13.40},
                    target_object_class="truck",
                    drone_count=2,
                    altitude_m=60.0,
                    speed_ms=10.0,
                    duration_s=120,
                    priority="normal",
                )
            ],
            reasoning="Standard recon plan",
        )

    async def _fake_start_workflow(*args, **kwargs):
        return "wf-ok"

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(smeac_agents, "parse_smeac_order", _fake_parse)
    monkeypatch.setattr(op_facade, "start_workflow", _fake_start_workflow)

    user = {"sub": "cmdr-smeac", "scope": "smeac:create smeac:read threat:write"}
    facade = SmeacFacade(session=sqlite_db_session, user=user, graph_client=in_memory_memgraph_client)
    res = await facade.submit_smeac_order(
        swarm.id,
        SmeacOrderCreateRequest(
            project_id="proj-smeac",
            swarm_id=swarm.id,
            situation="Clear valley",
            mission="Recon northern sector",
            execution="Fly north 500m",
        ),
    )
    order_id = str(res["order_id"])
    await sqlite_db_session.commit()

    outbox_rows = (
        await sqlite_db_session.execute(
            select(AnalyticsEventOutbox)
            .where(AnalyticsEventOutbox.project_id == "proj-smeac")
            .order_by(AnalyticsEventOutbox.ingest_ts.asc())
        )
    ).scalars().all()
    event_types = [r.event_type for r in outbox_rows]
    assert "smeac_submitted" in event_types
    assert "command_generated" in event_types
    assert "safety_verdict" in event_types
    verdict_row = next(r for r in outbox_rows if r.event_type == "safety_verdict")
    assert json.loads(verdict_row.payload_json)["verdict"] == "passed"

    # Also verify safety_check_activity with Feature #2 proof metadata & dispatch_edge_mission_activity
    session_factory = async_sessionmaker(bind=sqlite_db_session.bind, expire_on_commit=False)
    monkeypatch.setattr(db_engine, "async_session", session_factory)

    violations = await smeac_process.safety_check_activity(
        {
            "id": str(uuid.uuid4()),
            "order_id": order_id,
            "project_id": "proj-smeac",
            "swarm_id": str(swarm.id),
            "altitude_m": 600.0,
            "ruleset_hash": "sha256:ruleset-1",
            "ir_hash": "sha256:ir-2",
            "proof_ref": "proof-99",
        }
    )
    assert len(violations) == 1

    await smeac_process.dispatch_edge_mission_activity(
        {
            "order_id": order_id,
            "swarm_instance_id": str(swarm.id),
            "project_id": "proj-smeac",
            "commands": [],
        }
    )

    outbox_after = (
        await sqlite_db_session.execute(
            select(AnalyticsEventOutbox)
            .where(AnalyticsEventOutbox.project_id == "proj-smeac")
            .order_by(AnalyticsEventOutbox.ingest_ts.asc())
        )
    ).scalars().all()
    types_after = [r.event_type for r in outbox_after]
    assert "command_dispatched" in types_after
    blocked_verdicts = [
        json.loads(r.payload_json)
        for r in outbox_after
        if r.event_type == "safety_verdict" and json.loads(r.payload_json).get("verdict") == "blocked"
    ]
    assert len(blocked_verdicts) == 1
    assert blocked_verdicts[0]["ruleset_hash"] == "sha256:ruleset-1"
    assert blocked_verdicts[0]["ir_hash"] == "sha256:ir-2"
    assert blocked_verdicts[0]["proof_ref"] == "proof-99"


@pytest.mark.asyncio
async def test_corridor_phase_override_and_report_outbox_emissions(sqlite_db_session):
    from src.uservice.corridor.models.storage.survey import CorridorSurvey
    from src.uservice.corridor.operations.survey_service import (
        apply_operator_override_db,
        ingest_corridor_event,
    )
    from src.uservice.smeac.models.storage.smeac import SmeacOrder
    from src.uservice.swarm.models.storage.instance import SwarmInstance
    from src.uservice.telemetry.models.contract.events import SwarmTelemetryEvent

    swarm_id = uuid.uuid4()
    order_id = uuid.uuid4()
    cmd_id = uuid.uuid4()
    survey_id = uuid.uuid4()

    sqlite_db_session.add(
        SwarmInstance(
            id=swarm_id,
            project_id="proj-corr-out",
            name="Corridor Swarm",
            drone_count=2,
            status="active",
            created_by="cmdr-1",
        )
    )
    sqlite_db_session.add(
        SmeacOrder(
            id=order_id,
            project_id="proj-corr-out",
            swarm_instance_id=swarm_id,
            commander_id="cmdr-1",
            situation="Tunnel",
            mission="Survey",
            execution="Scout",
            status="executed",
        )
    )
    sqlite_db_session.add(
        CorridorSurvey(
            id=survey_id,
            project_id="proj-corr-out",
            swarm_instance_id=swarm_id,
            smeac_order_id=order_id,
            command_id=cmd_id,
            lead_scout_drone_id="drone-1",
            staging_hold_drone_ids=["drone-2"],
            corridor_descriptor="north subway gallery",
            requested_distance_m=150.0,
            phase="initializing",
            status="dispatched",
        )
    )
    await sqlite_db_session.flush()

    t0 = datetime(2026, 11, 24, 10, 0, tzinfo=timezone.utc)
    phase_ev = SwarmTelemetryEvent(
        event_id=uuid.uuid4(),
        timestamp=t0,
        project_id="proj-corr-out",
        swarm_id=str(swarm_id),
        drone_id="drone-1",
        metric_type="alert",
        lat=0.0,
        lon=0.0,
        flight_status="survey_advancing",
        extra={
            "command_source": "edge_corridor_survey",
            "survey_event_type": "corridor_phase",
            "survey_id": str(survey_id),
            "command_id": str(cmd_id),
            "from_phase": "initializing",
            "to_phase": "advancing",
            "reason": "corridor open",
            "rel_x_m": 0.0,
            "rel_y_m": 25.0,
            "rel_z_m": 2.5,
            "heading_deg": 0.0,
            "cumulative_distance_m": 25.0,
            "flight_status": "survey_advancing",
        },
    )
    assert await ingest_corridor_event(sqlite_db_session, phase_ev) is True

    report_ev = SwarmTelemetryEvent(
        event_id=uuid.uuid4(),
        timestamp=t0 + timedelta(seconds=20),
        project_id="proj-corr-out",
        swarm_id=str(swarm_id),
        drone_id="drone-1",
        metric_type="alert",
        lat=0.0,
        lon=0.0,
        flight_status="survey_completed",
        extra={
            "command_source": "edge_corridor_survey",
            "survey_event_type": "corridor_report",
            "survey_id": str(survey_id),
            "command_id": str(cmd_id),
            "status": "completed",
            "completion_reason": "target_distance_reached",
            "surveyed_distance_m": 150.0,
            "requested_distance_m": 150.0,
            "discovered_path": [],
            "structural_features": ["pillar"],
            "unexplored_branches": [],
            "snapshot_count": 0,
            "decision_count": 1,
            "finding_count": 0,
        },
    )
    assert await ingest_corridor_event(sqlite_db_session, report_ev) is True

    survey_obj = await sqlite_db_session.get(CorridorSurvey, survey_id)
    assert survey_obj is not None
    await apply_operator_override_db(
        sqlite_db_session,
        survey=survey_obj,
        commander_id="cmdr-1",
        override_type="recall",
        rationale="Battery margin",
    )
    await sqlite_db_session.commit()

    rows = (
        await sqlite_db_session.execute(
            select(AnalyticsEventOutbox).where(AnalyticsEventOutbox.project_id == "proj-corr-out")
        )
    ).scalars().all()
    ev_types = {r.event_type for r in rows}
    assert {"corridor_phase", "corridor_report", "corridor_override"} <= ev_types
    assert all(r.category == "corridor" and r.survey_id == str(survey_id) for r in rows)
