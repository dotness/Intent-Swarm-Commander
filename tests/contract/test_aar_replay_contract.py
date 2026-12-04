"""Hermetic REST contract tests for AAR Replay endpoints (windows, track, timeline, corridors, export)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid

import httpx
import pytest

from src.uservice.analytics.operations.minio_store import MinioStore, MinioUnavailableError
from src.uservice.database.engine import get_db
from src.uservice.main import app
from src.uservice.security.jit import issue_jit_credential
from src.uservice.telemetry.operations.compactor import write_parquet_bytes


async def _headers(scopes: list[str]) -> dict[str, str]:
    tok = await issue_jit_credential(
        agent_name="aar-reviewer-1",
        scopes=scopes,
        lifetime_seconds=3600,
    )
    return {"Authorization": f"Bearer {tok['token']}"}


def _seed_row(ts: datetime, project_id: str, drone_id: str, lat: float) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "timestamp": ts,
        "ingested_at": ts,
        "project_id": project_id,
        "swarm_id": "swarm-alpha",
        "drone_id": drone_id,
        "metric_type": "telemetry",
        "lat": lat,
        "lon": 13.41,
        "alt_m": 60.0,
        "heading_deg": 45.0,
        "speed_ms": 10.0,
        "battery_pct": 91.0,
        "flight_status": "airborne",
        "target_class": None,
        "confidence": None,
        "snapshot_uri": None,
        "mission_id": "mission-replay",
        "replayed": False,
        "extra_json": None,
    }


@pytest.mark.asyncio
async def test_replay_windows_and_track_contract_and_auth(
    sqlite_db_session,
    local_minio_store: MinioStore,
):
    async def _override_db():
        yield sqlite_db_session

    app.dependency_overrides[get_db] = _override_db
    app.state.minio_store = local_minio_store
    try:
        await local_minio_store.ensure_buckets()
        t0 = datetime(2026, 11, 22, 9, 0, 0, tzinfo=timezone.utc)
        rows_alpha = [
            _seed_row(t0 + timedelta(seconds=i * 5), "theater-alpha", "drone-1", 52.52 + i * 0.0001)
            for i in range(4)
        ]
        rows_beta = [
            _seed_row(t0 + timedelta(seconds=5), "theater-beta", "drone-beta", 48.10)
        ]
        await local_minio_store.put_object(
            MinioStore.PARQUET_BUCKET,
            f"projects/theater-alpha/dt={t0:%Y-%m-%d}/{t0:%H}/telemetry_{t0:%Y%m%dT%H%M%S}_a.parquet",
            write_parquet_bytes(rows_alpha),
            content_type="application/octet-stream",
        )
        await local_minio_store.put_object(
            MinioStore.PARQUET_BUCKET,
            f"projects/theater-beta/dt={t0:%Y-%m-%d}/{t0:%H}/telemetry_{t0:%Y%m%dT%H%M%S}_b.parquet",
            write_parquet_bytes(rows_beta),
            content_type="application/octet-stream",
        )

        read_headers = await _headers(["analytics:read"])
        limited_headers = await _headers(["swarm:read"])

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client:
            # Missing analytics:read scope -> 403
            r_forbidden = await client.post(
                "/api/v1/analytics/aar",
                headers=limited_headers,
                json={"project_id": "theater-alpha", "query_type": "windows"},
            )
            assert r_forbidden.status_code == 403

            # Invalid bucket_seconds -> 422
            r_invalid = await client.post(
                "/api/v1/analytics/aar",
                headers=read_headers,
                json={"project_id": "theater-alpha", "query_type": "track", "bucket_seconds": 7},
            )
            assert r_invalid.status_code == 422

            # Windows discovery (GET & POST)
            r_win = await client.get(
                "/api/v1/analytics/aar",
                headers=read_headers,
                params={"project_id": "theater-alpha", "query_type": "windows"},
            )
            assert r_win.status_code == 200
            win_data = r_win.json()["data"]
            assert win_data["row_count"] == 1
            assert "drone-1" in win_data["rows"][0]["drone_ids"]
            assert "drone-beta" not in win_data["rows"][0]["drone_ids"]

            # Track query (POST)
            r_track = await client.post(
                "/api/v1/analytics/aar",
                headers=read_headers,
                json={
                    "project_id": "theater-alpha",
                    "query_type": "track",
                    "from_ts": t0.isoformat(),
                    "to_ts": (t0 + timedelta(seconds=20)).isoformat(),
                    "bucket_seconds": 5,
                },
            )
            assert r_track.status_code == 200
            track_data = r_track.json()["data"]
            assert track_data["row_count"] == 4
            assert all(row["drone_id"] == "drone-1" for row in track_data["rows"])
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_replay_fails_closed_500_on_minio_outage(sqlite_db_session):
    class _BrokenMinioStore:
        PARQUET_BUCKET = MinioStore.PARQUET_BUCKET
        SNAPSHOT_BUCKET = MinioStore.SNAPSHOT_BUCKET

        async def list_objects(self, *args, **kwargs):
            raise MinioUnavailableError("MinIO connection refused")

        async def list_prefixes(self, *args, **kwargs):
            raise MinioUnavailableError("MinIO connection refused")

    async def _override_db():
        yield sqlite_db_session

    app.dependency_overrides[get_db] = _override_db
    app.state.minio_store = _BrokenMinioStore()
    try:
        read_headers = await _headers(["analytics:read"])
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client:
            r_err = await client.post(
                "/api/v1/analytics/aar",
                headers=read_headers,
                json={"project_id": "theater-alpha", "query_type": "track"},
            )
            assert r_err.status_code == 500
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_timeline_contract_enriches_target_id_and_archival_status(
    sqlite_db_session,
    in_memory_memgraph_client,
    local_minio_store: MinioStore,
):
    from src.uservice.analytics.operations.event_compactor import (
        UnifiedEventCompactor,
        enqueue_outbox_event,
        write_events_parquet_bytes,
    )
    from src.uservice.telemetry.models.contract.events import SwarmTelemetryEvent
    from src.uservice.threat.operations.correlator import TargetCorrelator
    from sqlalchemy.ext.asyncio import async_sessionmaker

    async def _override_db():
        yield sqlite_db_session

    app.dependency_overrides[get_db] = _override_db
    app.state.minio_store = local_minio_store
    app.state.memgraph_client = in_memory_memgraph_client
    session_factory = async_sessionmaker(bind=sqlite_db_session.bind, expire_on_commit=False)
    compactor = UnifiedEventCompactor(session_factory=session_factory, minio_store=local_minio_store, flush_interval_s=10.0)
    app.state.event_compactor = compactor

    try:
        await local_minio_store.ensure_buckets()
        t0 = datetime(2026, 11, 23, 14, 0, 0, tzinfo=timezone.utc)
        det_id = uuid.uuid4()
        correlator = TargetCorrelator(graph_client=in_memory_memgraph_client)
        corr_res = await correlator.ingest_detection(
            SwarmTelemetryEvent(
                event_id=det_id,
                timestamp=t0,
                ingested_at=t0,
                project_id="theater-tl",
                swarm_id="swarm-1",
                drone_id="drone-1",
                metric_type="detection",
                lat=52.52,
                lon=13.40,
                alt_m=50.0,
                target_class="apc",
                confidence=0.95,
                snapshot_uri="s3://tactical-snapshots/projects/theater-tl/snap.jpg",
            )
        )
        expected_target_id = corr_res["target_id"]

        tel_row = {
            **_seed_row(t0, "theater-tl", "drone-1", 52.52),
            "event_id": str(det_id),
            "metric_type": "detection",
            "target_class": "apc",
            "confidence": 0.95,
            "snapshot_uri": "s3://tactical-snapshots/projects/theater-tl/snap.jpg",
        }
        await local_minio_store.put_object(
            MinioStore.PARQUET_BUCKET,
            f"projects/theater-tl/dt={t0:%Y-%m-%d}/{t0:%H}/telemetry_{t0:%Y%m%dT%H%M%S}_tl.parquet",
            write_parquet_bytes([tel_row]),
            content_type="application/octet-stream",
        )
        await local_minio_store.put_object(
            MinioStore.PARQUET_BUCKET,
            f"projects/theater-tl/events/dt={t0:%Y-%m-%d}/swarm=swarm-1/1700_ev.parquet",
            write_events_parquet_bytes(
                [
                    {
                        "event_id": str(uuid.uuid4()),
                        "source_ts": t0 + timedelta(seconds=2),
                        "ingest_ts": t0 + timedelta(seconds=2),
                        "project_id": "theater-tl",
                        "swarm_id": "swarm-1",
                        "drone_id": "drone-1",
                        "category": "hitl",
                        "event_type": "hitl_approved",
                        "actor_id": "cmdr-1",
                        "actor_type": "commander",
                        "order_id": None,
                        "command_id": "cmd-1",
                        "detection_event_id": str(det_id),
                        "target_id": None,
                        "survey_id": None,
                        "snapshot_uri": "s3://tactical-snapshots/projects/theater-tl/snap.jpg",
                        "summary": "HITL approved",
                        "payload_json": '{"decision": "approved"}',
                    }
                ]
            ),
            content_type="application/octet-stream",
        )

        # Seed one pending outbox row for archival status endpoint check
        enqueue_outbox_event(
            sqlite_db_session,
            project_id="theater-tl",
            swarm_id="swarm-1",
            category="hitl",
            event_type="hitl_requested",
            actor_id="system-vision",
            actor_type="system",
            summary="Pending test row",
            source_ts=t0,
            ingest_ts=t0,
        )
        await sqlite_db_session.commit()

        read_headers = await _headers(["analytics:read"])
        no_scope_headers = await _headers(["swarm:read"])

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client:
            r_tl = await client.post(
                "/api/v1/analytics/aar",
                headers=read_headers,
                json={"project_id": "theater-tl", "query_type": "timeline"},
            )
            assert r_tl.status_code == 200
            payload = r_tl.json()
            rows = payload["data"]["rows"]
            assert len(rows) == 2
            assert rows[0]["target_id"] == expected_target_id
            assert rows[0]["snapshot_proxy_url"] == f"/api/v1/analytics/detections/{det_id}/snapshot?project_id=theater-tl"
            assert rows[1]["target_id"] == expected_target_id
            assert "archival_stalled" in payload["meta"]

            r_arch_403 = await client.get(
                "/api/v1/analytics/archival/status",
                headers=no_scope_headers,
            )
            assert r_arch_403.status_code == 403

            r_arch = await client.get(
                "/api/v1/analytics/archival/status",
                headers=read_headers,
                params={"project_id": "theater-tl"},
            )
            assert r_arch.status_code == 200
            arch_data = r_arch.json()["data"]
            assert arch_data["pending_count"] == 1
    finally:
        app.dependency_overrides.clear()
        if hasattr(app.state, "event_compactor"):
            delattr(app.state, "event_compactor")


@pytest.mark.asyncio
async def test_corridor_replay_overlays_and_analytics_read_snapshot_bff(
    sqlite_db_session,
    local_minio_store: MinioStore,
):
    from src.uservice.corridor.models.storage.survey import CorridorSnapshot, CorridorSurvey
    from src.uservice.smeac.models.storage.smeac import SmeacOrder
    from src.uservice.swarm.models.storage.instance import SwarmInstance

    async def _override_db():
        yield sqlite_db_session

    app.dependency_overrides[get_db] = _override_db
    app.state.minio_store = local_minio_store
    try:
        await local_minio_store.ensure_buckets()
        swarm_a = uuid.uuid4()
        order_a = uuid.uuid4()
        cmd_a = uuid.uuid4()
        survey_a = uuid.uuid4()
        snap_a = uuid.uuid4()
        s3_key = f"projects/proj-corr-a/swarms/{swarm_a}/corridor-surveys/{survey_a}/{snap_a}.jpg"
        jpeg_bytes = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
        await local_minio_store.put_object(
            MinioStore.SNAPSHOT_BUCKET,
            s3_key,
            jpeg_bytes,
            content_type="image/jpeg",
        )

        sqlite_db_session.add(
            SwarmInstance(
                id=swarm_a,
                project_id="proj-corr-a",
                name="Scout-A",
                drone_count=2,
                status="active",
                created_by="cmdr-1",
            )
        )
        sqlite_db_session.add(
            SmeacOrder(
                id=order_a,
                project_id="proj-corr-a",
                swarm_instance_id=swarm_a,
                commander_id="cmdr-1",
                situation="Dark tunnel",
                mission="Survey",
                execution="Advance",
                status="executed",
            )
        )
        t0 = datetime(2026, 11, 24, 11, 0, tzinfo=timezone.utc)
        sqlite_db_session.add(
            CorridorSurvey(
                id=survey_a,
                project_id="proj-corr-a",
                swarm_instance_id=swarm_a,
                smeac_order_id=order_a,
                command_id=cmd_a,
                lead_scout_drone_id="drone-1",
                staging_hold_drone_ids=["drone-2"],
                corridor_descriptor="tunnel-north",
                requested_distance_m=100.0,
                surveyed_distance_m=45.0,
                phase="advancing",
                status="active",
                origin_pose=None,
                discovered_path=[
                    {
                        "sequence": 1,
                        "phase": "advancing",
                        "rel_x_m": 0.0,
                        "rel_y_m": 15.0,
                        "rel_z_m": 2.5,
                        "heading_deg": 0.0,
                        "cumulative_distance_m": 15.0,
                        "timestamp": t0.isoformat(),
                    }
                ],
                unexplored_branches=[],
                created_at=t0,
                updated_at=t0 + timedelta(seconds=30),
            )
        )
        sqlite_db_session.add(
            CorridorSnapshot(
                id=snap_a,
                survey_id=survey_a,
                drone_id="drone-1",
                sequence_num=1,
                phase="advancing",
                captured_at=t0 + timedelta(seconds=10),
                rel_x_m=0.0,
                rel_y_m=10.0,
                rel_z_m=2.5,
                heading_deg=0.0,
                cumulative_distance_m=10.0,
                visual_confidence=0.89,
                corridor_open=True,
                analysis_latency_ms=42.0,
                snapshot_uri=f"s3://{MinioStore.SNAPSHOT_BUCKET}/{s3_key}",
                byte_size=len(jpeg_bytes),
                structural_tags=["arch"],
            )
        )
        await sqlite_db_session.commit()

        analytics_only_headers = await _headers(["analytics:read"])
        forbidden_headers = await _headers(["hitl:read"])

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client:
            r_403 = await client.get(
                "/api/v1/analytics/replay/corridors",
                headers=forbidden_headers,
                params={"project_id": "proj-corr-a"},
            )
            assert r_403.status_code == 403

            r_list = await client.get(
                "/api/v1/analytics/replay/corridors",
                headers=analytics_only_headers,
                params={"project_id": "proj-corr-a"},
            )
            assert r_list.status_code == 200
            surveys = r_list.json()["data"]["surveys"]
            assert len(surveys) == 1
            srv = surveys[0]
            assert srv["survey_id"] == str(survey_a)
            assert srv["origin_pose"] is None
            proxy_url = srv["snapshots"][0]["image_proxy_url"]
            assert proxy_url == f"/api/v1/analytics/replay/corridors/{survey_a}/snapshots/{snap_a}?project_id=proj-corr-a"

            # Analytics-only operator can fetch BFF corridor snapshot directly (`T030`)
            r_snap = await client.get(proxy_url, headers=analytics_only_headers)
            assert r_snap.status_code == 200
            assert r_snap.content == jpeg_bytes
            assert r_snap.headers.get("x-content-type-options") == "nosniff"
            assert "no-store" in (r_snap.headers.get("cache-control") or "")

            # Cross-project IDOR returns 404
            r_idor = await client.get(
                f"/api/v1/analytics/replay/corridors/{survey_a}/snapshots/{snap_a}?project_id=proj-corr-b",
                headers=analytics_only_headers,
            )
            assert r_idor.status_code == 404
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_bundle_export_endpoint_and_offline_cli_exit_codes(
    tmp_path,
    sqlite_db_session,
    local_minio_store: MinioStore,
    monkeypatch,
):
    import json
    import subprocess
    import sys
    import zipfile
    from sqlalchemy import select
    from scripts.generate_aar_signing_key import generate_ed25519_keypair
    from src.uservice.operation.audit import AuditEvent, AuditEventType

    async def _override_db():
        yield sqlite_db_session

    app.dependency_overrides[get_db] = _override_db
    app.state.minio_store = local_minio_store
    try:
        await local_minio_store.ensure_buckets()
        t0 = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
        det_id = str(uuid.uuid4())
        snap_key = f"projects/theater-exp/det/{det_id}.jpg"
        snap_uri = f"s3://{MinioStore.SNAPSHOT_BUCKET}/{snap_key}"
        jpeg_bytes = b"\xff\xd8\xff\xe0EXPORT\xff\xd9"
        await local_minio_store.put_object(MinioStore.SNAPSHOT_BUCKET, snap_key, jpeg_bytes, "image/jpeg")

        row = {
            **_seed_row(t0, "theater-exp", "drone-1", 52.52),
            "event_id": det_id,
            "metric_type": "detection",
            "target_class": "truck",
            "confidence": 0.9,
            "snapshot_uri": snap_uri,
        }
        await local_minio_store.put_object(
            MinioStore.PARQUET_BUCKET,
            f"projects/theater-exp/dt={t0:%Y-%m-%d}/{t0:%H}/telemetry_{t0:%Y%m%dT%H%M%S}_e.parquet",
            write_parquet_bytes([row]),
            content_type="application/octet-stream",
        )

        read_headers = await _headers(["analytics:read"])
        limited_headers = await _headers(["swarm:read"])
        body_ok = {
            "project_id": "theater-exp",
            "from_ts": (t0 - timedelta(seconds=10)).isoformat(),
            "to_ts": (t0 + timedelta(seconds=30)).isoformat(),
        }

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client:
            # Missing analytics:read -> 403
            r_403 = await client.post("/api/v1/analytics/aar/export", headers=limited_headers, json=body_ok)
            assert r_403.status_code == 403

            # Missing signing key -> 503
            monkeypatch.delenv("AAR_SIGNING_PRIVATE_KEY_PATH", raising=False)
            monkeypatch.delenv("AAR_SIGNING_PRIVATE_KEY_PEM", raising=False)
            r_503 = await client.post("/api/v1/analytics/aar/export", headers=read_headers, json=body_ok)
            assert r_503.status_code == 503

            # Configure signing key
            key_info = generate_ed25519_keypair(tmp_path / "keys", "api-export-k1")
            monkeypatch.setenv("AAR_SIGNING_PRIVATE_KEY_PATH", key_info["private_key_path"])
            monkeypatch.setenv("AAR_SIGNING_KEY_ID", "api-export-k1")

            # Window exceeds 24h limit -> 422
            r_422 = await client.post(
                "/api/v1/analytics/aar/export",
                headers=read_headers,
                json={
                    "project_id": "theater-exp",
                    "from_ts": t0.isoformat(),
                    "to_ts": (t0 + timedelta(hours=30)).isoformat(),
                },
            )
            assert r_422.status_code == 422

            # Valid export -> 200 ZIP + headers + AuditEvent
            r_ok = await client.post("/api/v1/analytics/aar/export", headers=read_headers, json=body_ok)
            assert r_ok.status_code == 200
            assert r_ok.headers.get("content-type", "").startswith("application/zip")
            assert "attachment" in (r_ok.headers.get("content-disposition") or "")
            assert r_ok.headers.get("x-content-type-options") == "nosniff"
            assert "no-store" in (r_ok.headers.get("cache-control") or "")
            assert r_ok.headers.get("x-bundle-id")
            assert r_ok.headers.get("x-bundle-key-id") == "api-export-k1"

            bundle_path = tmp_path / "downloaded.zip"
            bundle_path.write_bytes(r_ok.content)

            # AuditEvent logged
            aud_rows = (
                await sqlite_db_session.execute(
                    select(AuditEvent).where(AuditEvent.event_type == AuditEventType.AAR_BUNDLE_EXPORTED)
                )
            ).scalars().all()
            assert len(aud_rows) == 1

            # Verify CLI exit 0 on unmodified bundle
            proc_ok = subprocess.run(
                [
                    sys.executable,
                    "scripts/verify_audit_bundle.py",
                    "--bundle",
                    str(bundle_path),
                    "--public-key",
                    key_info["public_key_path"],
                    "--json",
                ],
                capture_output=True,
                text=True,
            )
            assert proc_ok.returncode == 0, proc_ok.stderr
            cli_json = json.loads(proc_ok.stdout)
            assert cli_json["valid"] is True
            assert cli_json["signature_valid"] is True

            # Tamper and check CLI exit 1
            tampered_path = tmp_path / "tampered.zip"
            with zipfile.ZipFile(bundle_path, "r") as zin, zipfile.ZipFile(tampered_path, "w") as zout:
                for info in zin.infolist():
                    data = b"TAMPERED" if info.filename == "events/timeline_events.json" else zin.read(info.filename)
                    zout.writestr(info.filename, data)

            proc_fail = subprocess.run(
                [
                    sys.executable,
                    "scripts/verify_audit_bundle.py",
                    "--bundle",
                    str(tampered_path),
                    "--public-key",
                    key_info["public_key_path"],
                    "--json",
                ],
                capture_output=True,
                text=True,
            )
            assert proc_fail.returncode == 1
            fail_json = json.loads(proc_fail.stdout)
            assert fail_json["valid"] is False

            # Missing path -> exit 2
            proc_err = subprocess.run(
                [
                    sys.executable,
                    "scripts/verify_audit_bundle.py",
                    "--bundle",
                    str(tmp_path / "nonexistent.zip"),
                    "--public-key",
                    key_info["public_key_path"],
                ],
                capture_output=True,
                text=True,
            )
            assert proc_err.returncode == 2
    finally:
        app.dependency_overrides.clear()
