"""Hermetic unit tests for MissionBundleExporter and pure offline verify_audit_bundle."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import stat
import uuid
import zipfile

import pytest

from scripts.generate_aar_signing_key import generate_ed25519_keypair
from src.uservice.analytics.models.contract.aar import (
    AarBundleExportRequest,
    CorridorReplayOverlayRecord,
)
from src.uservice.analytics.operations.bundle_exporter import (
    BundleLimitExceededError,
    MissionBundleExporter,
    SigningKeyUnavailableError,
    SnapshotEvidenceMissingError,
)
from src.uservice.analytics.operations.bundle_verifier import verify_audit_bundle
from src.uservice.analytics.operations.duckdb_runner import DuckdbAarRunner
from src.uservice.analytics.operations.event_compactor import write_events_parquet_bytes
from src.uservice.analytics.operations.minio_store import MinioStore
from src.uservice.telemetry.operations.compactor import write_parquet_bytes


def _make_raw_tel_row(ts: datetime, event_id: str, project_id: str, snapshot_uri: str | None = None) -> dict:
    return {
        "event_id": event_id,
        "timestamp": ts,
        "ingested_at": ts,
        "project_id": project_id,
        "swarm_id": "swarm-b1",
        "drone_id": "drone-1",
        "metric_type": "detection" if snapshot_uri else "navigation",
        "lat": 52.52,
        "lon": 13.40,
        "alt_m": 45.0,
        "heading_deg": 90.0,
        "speed_ms": 12.0,
        "battery_pct": 85.0,
        "flight_status": "airborne",
        "target_class": "truck" if snapshot_uri else None,
        "confidence": 0.94 if snapshot_uri else None,
        "snapshot_uri": snapshot_uri,
        "mission_id": "cmd-1",
        "replayed": False,
        "extra_json": None,
    }


def _rewrite_zip(src_bytes: bytes, *, modify: dict[str, bytes] | None = None, remove: set[str] | None = None, add: dict[str, bytes] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(src_bytes), "r") as zin, zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            if remove and info.filename in remove:
                continue
            data = modify[info.filename] if (modify and info.filename in modify) else zin.read(info.filename)
            zout.writestr(info.filename, data)
        if add:
            for name, data in add.items():
                zout.writestr(name, data)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_export_bundle_layout_and_tamper_detection(
    tmp_path: Path,
    local_minio_store: MinioStore,
):
    await local_minio_store.ensure_buckets()
    key_info = generate_ed25519_keypair(tmp_path / "keys", "bundle-test-k1")

    t0 = datetime(2026, 11, 25, 10, 0, 0, tzinfo=timezone.utc)
    det_id = str(uuid.uuid4())
    corr_srv_id = str(uuid.uuid4())
    corr_snap_id = str(uuid.uuid4())

    det_uri = f"s3://{MinioStore.SNAPSHOT_BUCKET}/projects/proj-bundle/det/{det_id}.jpg"
    corr_uri = f"s3://{MinioStore.SNAPSHOT_BUCKET}/projects/proj-bundle/swarms/swarm-b1/corridor-surveys/{corr_srv_id}/{corr_snap_id}.jpg"
    jpeg_det = b"\xff\xd8\xff\xe0DET\xff\xd9"
    jpeg_corr = b"\xff\xd8\xff\xe0CORR\xff\xd9"

    await local_minio_store.put_object(MinioStore.SNAPSHOT_BUCKET, f"projects/proj-bundle/det/{det_id}.jpg", jpeg_det, "image/jpeg")
    await local_minio_store.put_object(MinioStore.SNAPSHOT_BUCKET, f"projects/proj-bundle/swarms/swarm-b1/corridor-surveys/{corr_srv_id}/{corr_snap_id}.jpg", jpeg_corr, "image/jpeg")

    tel_rows = [
        _make_raw_tel_row(t0, str(uuid.uuid4()), "proj-bundle"),
        _make_raw_tel_row(t0 + timedelta(seconds=5), det_id, "proj-bundle", det_uri),
    ]
    evt_rows = [
        {
            "event_id": str(uuid.uuid4()),
            "source_ts": t0 + timedelta(seconds=8),
            "ingest_ts": t0 + timedelta(seconds=8),
            "project_id": "proj-bundle",
            "swarm_id": "swarm-b1",
            "drone_id": "drone-1",
            "category": "hitl",
            "event_type": "hitl_approved",
            "actor_id": "cmdr-bundle",
            "actor_type": "commander",
            "order_id": "ord-1",
            "command_id": "cmd-1",
            "detection_event_id": det_id,
            "target_id": None,
            "survey_id": None,
            "snapshot_uri": det_uri,
            "summary": "HITL approved",
            "payload_json": '{"decision": "approved"}',
        }
    ]
    await local_minio_store.put_object(
        MinioStore.PARQUET_BUCKET,
        f"projects/proj-bundle/dt={t0:%Y-%m-%d}/{t0:%H}/tel.parquet",
        write_parquet_bytes(tel_rows),
        "application/octet-stream",
    )
    await local_minio_store.put_object(
        MinioStore.PARQUET_BUCKET,
        f"projects/proj-bundle/events/dt={t0:%Y-%m-%d}/swarm=swarm-b1/ev.parquet",
        write_events_parquet_bytes(evt_rows),
        "application/octet-stream",
    )

    corridor_overlays = [
        CorridorReplayOverlayRecord(
            survey_id=corr_srv_id,
            project_id="proj-bundle",
            swarm_id="swarm-b1",
            lead_scout_drone_id="drone-1",
            corridor_descriptor="tunnel-b",
            requested_distance_m=50.0,
            status="completed",
            phase="completed",
            snapshots=[{"snapshot_id": corr_snap_id, "snapshot_uri": corr_uri, "sequence_num": 1}],
        )
    ]

    exporter = MissionBundleExporter(
        minio_store=local_minio_store,
        duckdb_runner=DuckdbAarRunner(local_minio_store),
        private_key_path=key_info["private_key_path"],
        key_id="bundle-test-k1",
    )
    result = await exporter.export_bundle(
        request=AarBundleExportRequest(
            project_id="proj-bundle",
            from_ts=t0 - timedelta(seconds=5),
            to_ts=t0 + timedelta(seconds=30),
        ),
        exported_by="analyst-1",
        corridors=corridor_overlays,
    )

    bundle_path = tmp_path / "valid_bundle.zip"
    bundle_path.write_bytes(result.zip_bytes)

    with zipfile.ZipFile(bundle_path, "r") as zf:
        names = set(zf.namelist())
        assert "tracks/telemetry_raw.parquet" in names
        assert not any("downsample" in n or "bucket" in n for n in names)
        assert f"snapshots/detections/{det_id}.jpg" in names
        assert f"snapshots/corridors/{corr_snap_id}.jpg" in names
        assert {"metadata.json", "events/timeline_events.parquet", "events/timeline_events.json", "corridors/surveys.json", "manifest.json", "manifest.sig"} <= names

    # 1. Valid unmodified verification
    verified = verify_audit_bundle(bundle_path, Path(key_info["public_key_path"]))
    assert verified.valid is True
    assert verified.signature_valid is True
    assert verified.errors == []
    assert verified.verified_artifact_count >= 7

    # 2. Wrong out-of-band public key rejected (`Clarify Q3`)
    other_keys = generate_ed25519_keypair(tmp_path / "other_keys", "wrong-k")
    bad_key_res = verify_audit_bundle(bundle_path, Path(other_keys["public_key_path"]))
    assert bad_key_res.valid is False
    assert bad_key_res.signature_valid is False
    assert any(e.code == "SIGNATURE_INVALID" for e in bad_key_res.errors)

    # 3. Embedded public key cannot override trusted out-of-band key + causes unexpected artifact
    embedded_bundle = tmp_path / "embedded.zip"
    embedded_bundle.write_bytes(
        _rewrite_zip(result.zip_bytes, add={"trusted.pub.pem": Path(other_keys["public_key_path"]).read_bytes()})
    )
    emb_res = verify_audit_bundle(embedded_bundle, Path(key_info["public_key_path"]))
    assert emb_res.valid is False
    assert any(e.code == "ARTIFACT_UNEXPECTED" and e.path == "trusted.pub.pem" for e in emb_res.errors)

    # 4. Tampered artifact detected & named
    tampered_bundle = tmp_path / "tampered.zip"
    tampered_bundle.write_bytes(
        _rewrite_zip(result.zip_bytes, modify={"events/timeline_events.json": b'[{"tampered": true}]'})
    )
    tampered_res = verify_audit_bundle(tampered_bundle, Path(key_info["public_key_path"]))
    assert tampered_res.valid is False
    assert any(e.code == "ARTIFACT_TAMPERED" and e.path == "events/timeline_events.json" for e in tampered_res.errors)

    # 5. Missing artifact detected & named
    missing_bundle = tmp_path / "missing.zip"
    missing_bundle.write_bytes(_rewrite_zip(result.zip_bytes, remove={"tracks/telemetry_raw.parquet"}))
    missing_res = verify_audit_bundle(missing_bundle, Path(key_info["public_key_path"]))
    assert missing_res.valid is False
    assert any(e.code == "ARTIFACT_MISSING" and e.path == "tracks/telemetry_raw.parquet" for e in missing_res.errors)


def test_verify_rejects_zip_slip_symlinks_duplicates_and_size_limit(tmp_path: Path):
    keys = generate_ed25519_keypair(tmp_path / "keys", "sec-k1")
    pub = Path(keys["public_key_path"])

    # Zip-slip traversal
    slip_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(slip_zip, "w") as zf:
        zf.writestr("../evil.txt", b"pwn")
    r_slip = verify_audit_bundle(slip_zip, pub)
    assert r_slip.valid is False
    assert any(e.code == "PATH_TRAVERSAL" for e in r_slip.errors)

    # Symlink entry
    sym_zip = tmp_path / "sym.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        zi = zipfile.ZipInfo("link.txt")
        zi.create_system = 3
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, b"/etc/passwd")
    r_sym = verify_audit_bundle(sym_zip, pub)
    assert r_sym.valid is False
    assert any(e.code == "PATH_TRAVERSAL" for e in r_sym.errors)

    # Duplicate entry
    dup_zip = tmp_path / "dup.zip"
    with zipfile.ZipFile(dup_zip, "w") as zf:
        zf.writestr("a.txt", b"1")
        zf.writestr("a.txt", b"2")
    r_dup = verify_audit_bundle(dup_zip, pub)
    assert r_dup.valid is False
    assert any(e.code == "ARCHIVE_INVALID" for e in r_dup.errors)

    # Oversized uncompressed limit (zip bomb protection)
    big_zip = tmp_path / "big.zip"
    with zipfile.ZipFile(big_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.bin", b"A" * 4096)
    r_big = verify_audit_bundle(big_zip, pub, max_bytes=1024)
    assert r_big.valid is False
    assert any(e.code == "ARCHIVE_LIMIT_EXCEEDED" for e in r_big.errors)


@pytest.mark.asyncio
async def test_exporter_fails_closed_on_missing_key_caps_and_missing_snapshot(
    tmp_path: Path,
    local_minio_store: MinioStore,
    monkeypatch,
):
    await local_minio_store.ensure_buckets()
    monkeypatch.delenv("AAR_SIGNING_PRIVATE_KEY_PATH", raising=False)
    monkeypatch.delenv("AAR_SIGNING_PRIVATE_KEY_PEM", raising=False)

    t0 = datetime(2026, 11, 25, 11, 0, tzinfo=timezone.utc)
    det_id = str(uuid.uuid4())
    missing_uri = f"s3://{MinioStore.SNAPSHOT_BUCKET}/projects/proj-fail/det/{det_id}.jpg"
    await local_minio_store.put_object(
        MinioStore.PARQUET_BUCKET,
        f"projects/proj-fail/dt={t0:%Y-%m-%d}/{t0:%H}/tel.parquet",
        write_parquet_bytes([_make_raw_tel_row(t0, det_id, "proj-fail", missing_uri)]),
        "application/octet-stream",
    )

    # Missing key -> SigningKeyUnavailableError
    no_key_exp = MissionBundleExporter(
        minio_store=local_minio_store,
        duckdb_runner=DuckdbAarRunner(local_minio_store),
    )
    with pytest.raises(SigningKeyUnavailableError):
        await no_key_exp.export_bundle(
            request=AarBundleExportRequest(project_id="proj-fail", from_ts=t0, to_ts=t0 + timedelta(minutes=5)),
            exported_by="analyst",
        )

    # Valid key -> tests limits and missing snapshot
    keys = generate_ed25519_keypair(tmp_path / "k", "fail-k")
    exp = MissionBundleExporter(
        minio_store=local_minio_store,
        duckdb_runner=DuckdbAarRunner(local_minio_store),
        private_key_path=keys["private_key_path"],
        max_window_hours=2,
        max_snapshots=5,
        max_bytes=10_000_000,
    )

    with pytest.raises(BundleLimitExceededError):
        await exp.export_bundle(
            request=AarBundleExportRequest(project_id="proj-fail", from_ts=t0, to_ts=t0 + timedelta(hours=3)),
            exported_by="analyst",
        )

    # Missing MinIO snapshot -> fail-closed SnapshotEvidenceMissingError
    with pytest.raises(SnapshotEvidenceMissingError):
        await exp.export_bundle(
            request=AarBundleExportRequest(project_id="proj-fail", from_ts=t0 - timedelta(minutes=1), to_ts=t0 + timedelta(minutes=5)),
            exported_by="analyst",
        )
