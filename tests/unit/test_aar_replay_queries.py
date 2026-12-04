"""Unit tests for DuckDB AAR replay queries (track, windows, legacy fallback, 30m x 5-drone benchmark)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import time
import uuid

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pydantic import ValidationError

from src.uservice.analytics.models.contract.aar import AarQueryRequest
from src.uservice.analytics.operations.duckdb_runner import DuckdbAarRunner
from src.uservice.analytics.operations.minio_store import MinioStore
from src.uservice.telemetry.operations.compactor import write_parquet_bytes


def _make_legacy_parquet_without_ingested_at(rows: list[dict]) -> bytes:
    """Build Parquet bytes using the pre-013 schema lacking `ingested_at`."""
    schema = pa.schema(
        [
            ("event_id", pa.string()),
            ("timestamp", pa.timestamp("us", tz="UTC")),
            ("project_id", pa.string()),
            ("swarm_id", pa.string()),
            ("drone_id", pa.string()),
            ("metric_type", pa.string()),
            ("lat", pa.float64()),
            ("lon", pa.float64()),
            ("alt_m", pa.float64()),
            ("heading_deg", pa.float32()),
            ("speed_ms", pa.float32()),
            ("battery_pct", pa.float32()),
            ("flight_status", pa.string()),
            ("target_class", pa.string()),
            ("confidence", pa.float32()),
            ("snapshot_uri", pa.string()),
            ("mission_id", pa.string()),
            ("replayed", pa.bool_()),
            ("extra_json", pa.string()),
        ]
    )
    cols = {field.name: [r.get(field.name) for r in rows] for field in schema}
    table = pa.table(cols, schema=schema)
    buf = io.BytesIO()
    pq.write_table(table, buf, compression="snappy")
    return buf.getvalue()


def _tel_row(
    *,
    ts: datetime,
    ingested_at: datetime | None = None,
    project_id: str = "default-theater",
    swarm_id: str = "swarm-1",
    drone_id: str = "drone-1",
    metric_type: str = "telemetry",
    lat: float = 52.52,
    lon: float = 13.40,
    alt_m: float = 45.0,
    battery_pct: float = 88.0,
) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "timestamp": ts,
        "ingested_at": ingested_at or ts,
        "project_id": project_id,
        "swarm_id": swarm_id,
        "drone_id": drone_id,
        "metric_type": metric_type,
        "lat": lat,
        "lon": lon,
        "alt_m": alt_m,
        "heading_deg": 90.0,
        "speed_ms": 12.0,
        "battery_pct": battery_pct,
        "flight_status": "airborne",
        "target_class": "truck" if metric_type == "detection" else None,
        "confidence": 0.91 if metric_type == "detection" else None,
        "snapshot_uri": "s3://tactical-snapshots/snap.jpg" if metric_type == "detection" else None,
        "mission_id": "mission-1",
        "replayed": False,
        "extra_json": None,
    }


def _partition_key(project_id: str, dt: datetime, suffix: str) -> str:
    return (
        f"projects/{project_id}/dt={dt:%Y-%m-%d}/{dt:%H}/"
        f"telemetry_{dt:%Y%m%dT%H%M%S}_{suffix}.parquet"
    )


def test_request_validation_rejects_invalid_bucket_and_bounds():
    with pytest.raises(ValidationError):
        AarQueryRequest(query_type="track", bucket_seconds=7)

    t0 = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)
    with pytest.raises(ValidationError):
        AarQueryRequest(query_type="track", from_ts=t0, to_ts=t0 - timedelta(seconds=1))


@pytest.mark.asyncio
async def test_track_query_buckets_per_drone_and_isolates_project(local_minio_store: MinioStore):
    await local_minio_store.ensure_buckets()
    base = datetime(2026, 11, 20, 10, 0, 0, tzinfo=timezone.utc)

    rows_a = []
    for sec in range(0, 15):
        ts = base + timedelta(seconds=sec)
        rows_a.append(_tel_row(ts=ts, project_id="proj-a", drone_id="drone-1", lat=52.52 + sec * 0.0001))
        rows_a.append(_tel_row(ts=ts, project_id="proj-a", drone_id="drone-2", lat=52.53 + sec * 0.0001))

    rows_b = [
        _tel_row(ts=base + timedelta(seconds=2), project_id="proj-b", drone_id="drone-x", lat=48.0),
    ]

    await local_minio_store.put_object(
        MinioStore.PARQUET_BUCKET,
        _partition_key("proj-a", base, "a"),
        write_parquet_bytes(rows_a),
        content_type="application/octet-stream",
    )
    await local_minio_store.put_object(
        MinioStore.PARQUET_BUCKET,
        _partition_key("proj-b", base, "b"),
        write_parquet_bytes(rows_b),
        content_type="application/octet-stream",
    )

    runner = DuckdbAarRunner(local_minio_store)
    resp = await runner.execute_aar(
        project_id="proj-a",
        query_type="track",
        from_ts=base,
        to_ts=base + timedelta(seconds=14),
        bucket_seconds=5,
    )
    assert resp["query_type"] == "track"
    assert resp["engine"] == "duckdb"
    drones = {r["drone_id"] for r in resp["rows"]}
    assert drones == {"drone-1", "drone-2"}
    assert "drone-x" not in drones
    assert resp["row_count"] == 6
    first = resp["rows"][0]
    assert {"bucket_ts", "source_ts", "ingest_ts", "drone_id", "swarm_id", "lat", "lon", "alt_m", "heading_deg", "speed_ms", "battery_pct", "flight_status", "replayed", "sample_count"} <= set(first.keys())


@pytest.mark.asyncio
async def test_windows_query_discovers_sessions_and_handles_legacy_parquet(local_minio_store: MinioStore):
    await local_minio_store.ensure_buckets()
    w1_start = datetime(2026, 11, 20, 8, 0, 0, tzinfo=timezone.utc)
    w2_start = datetime(2026, 11, 20, 10, 0, 0, tzinfo=timezone.utc)

    legacy_rows = [
        _tel_row(ts=w1_start + timedelta(seconds=i * 10), project_id="proj-win", drone_id="drone-legacy")
        for i in range(4)
    ]
    new_rows = [
        _tel_row(
            ts=w2_start + timedelta(seconds=i * 10),
            project_id="proj-win",
            drone_id="drone-new",
            metric_type="detection" if i == 2 else "telemetry",
        )
        for i in range(4)
    ]

    await local_minio_store.put_object(
        MinioStore.PARQUET_BUCKET,
        _partition_key("proj-win", w1_start, "legacy"),
        _make_legacy_parquet_without_ingested_at(legacy_rows),
        content_type="application/octet-stream",
    )
    await local_minio_store.put_object(
        MinioStore.PARQUET_BUCKET,
        _partition_key("proj-win", w2_start, "new"),
        write_parquet_bytes(new_rows),
        content_type="application/octet-stream",
    )

    runner = DuckdbAarRunner(local_minio_store)
    resp = await runner.execute_aar(
        project_id="proj-win", query_type="windows", gap_seconds=60.0
    )
    assert resp["row_count"] == 2
    newest, older = resp["rows"][0], resp["rows"][1]
    assert newest["window_start_ts"] > older["window_start_ts"]
    assert "drone-new" in newest["drone_ids"]
    assert newest["detection_count"] == 1
    assert "drone-legacy" in older["drone_ids"]
    assert older["event_count"] == 4


@pytest.mark.asyncio
async def test_30min_5drones_replay_load_under_2s(local_minio_store: MinioStore):
    """SC-001: 30-min multi-drone (5 drones x 1Hz = 9,000 rows) track query completes < 2000 ms."""
    await local_minio_store.ensure_buckets()
    base = datetime(2026, 11, 21, 14, 0, 0, tzinfo=timezone.utc)

    batch: list[dict] = []
    for sec in range(1800):
        ts = base + timedelta(seconds=sec)
        for d in range(1, 6):
            batch.append(
                _tel_row(
                    ts=ts,
                    project_id="perf-theater",
                    swarm_id="swarm-perf",
                    drone_id=f"drone-{d}",
                    lat=52.5 + d * 0.001 + sec * 0.00001,
                    lon=13.4 + sec * 0.00001,
                    battery_pct=max(10.0, 99.0 - sec * 0.03),
                )
            )
    await local_minio_store.put_object(
        MinioStore.PARQUET_BUCKET,
        _partition_key("perf-theater", base, "perf"),
        write_parquet_bytes(batch),
        content_type="application/octet-stream",
    )

    runner = DuckdbAarRunner(local_minio_store)
    t_start = time.perf_counter()
    resp = await runner.execute_aar(
        project_id="perf-theater",
        query_type="track",
        from_ts=base,
        to_ts=base + timedelta(minutes=30),
        bucket_seconds=5,
        limit=5000,
    )
    elapsed_ms = (time.perf_counter() - t_start) * 1000.0
    assert elapsed_ms < 2000.0, f"SC-001 exceeded 2000ms budget: {elapsed_ms:.1f}ms"
    assert resp["execution_ms"] < 2000.0
    assert resp["row_count"] == 1800  # 30 min / 5s = 360 buckets * 5 drones = 1800 rows


@pytest.mark.asyncio
async def test_track_query_returns_limit_plus_one_pagination_metadata(local_minio_store: MinioStore):
    await local_minio_store.ensure_buckets()
    base = datetime(2026, 11, 21, 15, 0, 0, tzinfo=timezone.utc)
    rows = [
        _tel_row(ts=base + timedelta(seconds=i * 5), project_id="proj-page", drone_id="drone-1")
        for i in range(6)
    ]
    await local_minio_store.put_object(
        MinioStore.PARQUET_BUCKET,
        _partition_key("proj-page", base, "p"),
        write_parquet_bytes(rows),
        content_type="application/octet-stream",
    )
    runner = DuckdbAarRunner(local_minio_store)
    page1 = await runner.execute_aar(
        project_id="proj-page",
        query_type="track",
        bucket_seconds=5,
        limit=4,
    )
    assert page1["row_count"] == 4
    assert page1["has_more"] is True
    assert page1["next_from_ts"] is not None


@pytest.mark.asyncio
async def test_timeline_query_merges_dedups_orders_and_flags_skew(local_minio_store: MinioStore):
    from src.uservice.analytics.operations.event_compactor import write_events_parquet_bytes

    await local_minio_store.ensure_buckets()
    base = datetime(2026, 11, 22, 16, 0, 0, tzinfo=timezone.utc)
    shared_alert_id = str(uuid.uuid4())
    det1_id = str(uuid.uuid4())
    det_ddil_id = str(uuid.uuid4())

    tel_rows = [
        # Detection 1 with 3.5s ingest skew -> flagged
        {
            **_tel_row(
                ts=base + timedelta(seconds=10),
                ingested_at=base + timedelta(seconds=13, milliseconds=500),
                project_id="proj-tl",
                drone_id="drone-1",
                metric_type="detection",
            ),
            "event_id": det1_id,
        },
        # Autonomous avoidance alert (kept in timeline with lat/lon/alt_m)
        {
            **_tel_row(
                ts=base + timedelta(seconds=20),
                ingested_at=base + timedelta(seconds=20),
                project_id="proj-tl",
                drone_id="drone-2",
                metric_type="alert",
            ),
            "event_id": shared_alert_id,
            "extra_json": '{"command_source": "edge_autonomous", "obstacle_distance_m": 8.5}',
        },
        # Corridor survey telemetry alert (MUST be excluded from telemetry branch)
        {
            **_tel_row(
                ts=base + timedelta(seconds=25),
                project_id="proj-tl",
                drone_id="drone-3",
                metric_type="alert",
            ),
            "extra_json": '{"corridor_event_type": "corridor_phase", "survey_id": "srv-1"}',
        },
        # DDIL buffered detection: earlier source_ts (+5s) but much later ingest_ts (+120s)
        {
            **_tel_row(
                ts=base + timedelta(seconds=5),
                ingested_at=base + timedelta(seconds=120),
                project_id="proj-tl",
                drone_id="drone-1",
                metric_type="detection",
            ),
            "event_id": det_ddil_id,
            "replayed": True,
        },
    ]

    evt_rows = [
        # HITL approved event after det1
        {
            "event_id": str(uuid.uuid4()),
            "source_ts": base + timedelta(seconds=15),
            "ingest_ts": base + timedelta(seconds=15),
            "project_id": "proj-tl",
            "swarm_id": "swarm-1",
            "drone_id": "drone-1",
            "category": "hitl",
            "event_type": "hitl_approved",
            "actor_id": "cmdr-alpha",
            "actor_type": "commander",
            "order_id": None,
            "command_id": "cmd-1",
            "detection_event_id": det1_id,
            "target_id": None,
            "survey_id": None,
            "snapshot_uri": "s3://tactical-snapshots/snap.jpg",
            "summary": "HITL approved",
            "payload_json": '{"decision": "approved", "rationale": "Confirmed hostile"}',
        },
        # Canonical event duplicating shared_alert_id -> must win over telemetry duplicate
        {
            "event_id": shared_alert_id,
            "source_ts": base + timedelta(seconds=20),
            "ingest_ts": base + timedelta(seconds=21),
            "project_id": "proj-tl",
            "swarm_id": "swarm-1",
            "drone_id": "drone-2",
            "category": "command",
            "event_type": "edge_avoidance_canonical",
            "actor_id": "edge-drone-2",
            "actor_type": "system",
            "order_id": None,
            "command_id": "cmd-1",
            "detection_event_id": None,
            "target_id": None,
            "survey_id": None,
            "snapshot_uri": None,
            "summary": "Canonical edge avoidance",
            "payload_json": "{}",
        },
    ]

    await local_minio_store.put_object(
        MinioStore.PARQUET_BUCKET,
        _partition_key("proj-tl", base, "tel"),
        write_parquet_bytes(tel_rows),
        content_type="application/octet-stream",
    )
    await local_minio_store.put_object(
        MinioStore.PARQUET_BUCKET,
        f"projects/proj-tl/events/dt={base:%Y-%m-%d}/swarm=swarm-1/1700_evt.parquet",
        write_events_parquet_bytes(evt_rows),
        content_type="application/octet-stream",
    )

    runner = DuckdbAarRunner(local_minio_store)
    resp = await runner.execute_aar(
        project_id="proj-tl",
        query_type="timeline",
        skew_threshold_s=2.0,
    )
    # 4 distinct items (DDIL +5s, det1 +10s, HITL +15s, canonical alert +20s); corridor telemetry excluded & dup collapsed
    assert resp["row_count"] == 4
    rows = resp["rows"]
    assert [r["event_id"] for r in rows] == [
        det_ddil_id,
        det1_id,
        rows[2]["event_id"],
        shared_alert_id,
    ]
    assert rows[0]["replayed"] is True
    assert rows[0]["clock_skew_flagged"] is True
    assert rows[1]["clock_skew_flagged"] is True
    assert abs(rows[1]["skew_s"] - 3.5) < 0.05
    assert rows[1]["lat"] is not None and rows[1]["alt_m"] is not None
    assert rows[2]["category"] == "hitl"
    assert rows[2]["lat"] is None and rows[2]["actor_id"] == "cmdr-alpha"
    assert rows[3]["event_type"] == "edge_avoidance_canonical"

    # Category filter
    hitl_only = await runner.execute_aar(
        project_id="proj-tl",
        query_type="timeline",
        categories=["hitl"],
    )
    assert hitl_only["row_count"] == 1
    assert hitl_only["rows"][0]["category"] == "hitl"


@pytest.mark.asyncio
async def test_partition_pruning_skips_old_days_via_list_prefixes(local_minio_store: MinioStore):
    await local_minio_store.ensure_buckets()
    old_ts = datetime(2026, 11, 10, 9, 0, 0, tzinfo=timezone.utc)
    recent_ts = datetime(2026, 11, 27, 15, 0, 0, tzinfo=timezone.utc)

    await local_minio_store.put_object(
        MinioStore.PARQUET_BUCKET,
        f"projects/proj-prune/dt={old_ts:%Y-%m-%d}/swarm=old-swarm/old.parquet",
        write_parquet_bytes([_tel_row(ts=old_ts, project_id="proj-prune", swarm_id="old-swarm", drone_id="d-old")]),
        content_type="application/octet-stream",
    )
    await local_minio_store.put_object(
        MinioStore.PARQUET_BUCKET,
        f"projects/proj-prune/dt={recent_ts:%Y-%m-%d}/swarm=new-swarm/new.parquet",
        write_parquet_bytes([_tel_row(ts=recent_ts, project_id="proj-prune", swarm_id="new-swarm", drone_id="d-new")]),
        content_type="application/octet-stream",
    )

    listed_object_prefixes: list[str] = []
    orig_list_objects = local_minio_store.list_objects

    async def _tracked_list_objects(bucket: str, prefix: str = "", *, max_keys: int | None = None):
        listed_object_prefixes.append(prefix)
        return await orig_list_objects(bucket, prefix=prefix, max_keys=max_keys)

    local_minio_store.list_objects = _tracked_list_objects  # type: ignore[method-assign]
    runner = DuckdbAarRunner(local_minio_store)

    # 1. Bounded track query over recent window must not list ancient dt= partitions
    track_resp = await runner.execute_aar(
        project_id="proj-prune",
        query_type="track",
        swarm_id="new-swarm",
        from_ts=recent_ts - timedelta(minutes=5),
        to_ts=recent_ts + timedelta(minutes=5),
        bucket_seconds=5,
    )
    assert track_resp["row_count"] == 1
    assert track_resp["rows"][0]["drone_id"] == "d-new"
    assert not any("dt=2026-11-10" in p for p in listed_object_prefixes)
    assert any("swarm=new-swarm/" in p for p in listed_object_prefixes)

    # 2. Unbounded windows query stops after discovering the newest non-empty dt= partition
    listed_object_prefixes.clear()
    win_resp = await runner.execute_aar(project_id="proj-prune", query_type="windows")
    assert win_resp["row_count"] == 1
    assert win_resp["rows"][0]["drone_ids"] == ["d-new"]
    assert not any("dt=2026-11-10" in p for p in listed_object_prefixes)
    assert any("dt=2026-11-27" in p for p in listed_object_prefixes)
