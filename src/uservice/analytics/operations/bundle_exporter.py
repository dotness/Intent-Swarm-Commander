"""Tamper-evident Ed25519 + SHA-256 signed Mission Audit Bundle exporter."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
from typing import Any
import uuid
import zipfile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy.ext.asyncio import AsyncSession

from src.uservice.analytics.models.contract.aar import (
    AarBundleExportRequest,
    BundleArtifactEntry,
    BundleManifest,
    CorridorReplayOverlayRecord,
)
from src.uservice.analytics.models.storage.outbox import normalize_utc_dt
from src.uservice.analytics.operations.duckdb_runner import DuckdbAarRunner
from src.uservice.analytics.operations.event_compactor import write_events_parquet_bytes
from src.uservice.analytics.operations.minio_store import (
    MinioStore,
    ObjectNotFoundError,
    validate_object_key,
)
from src.uservice.operation.audit import ActorType, AuditEvent, AuditEventType
from src.uservice.telemetry.operations.compactor import write_parquet_bytes


class SigningKeyUnavailableError(RuntimeError):
    """Raised when the Ed25519 signing key is missing or invalid (maps to HTTP 503)."""


class BundleLimitExceededError(ValueError):
    """Raised when export window, snapshot count, or byte ceiling is exceeded (maps to HTTP 422)."""


class SnapshotEvidenceMissingError(FileNotFoundError):
    """Raised when any referenced detection or corridor snapshot is missing in MinIO (maps to HTTP 404)."""


@dataclass(frozen=True)
class ExportedBundle:
    bundle_id: str
    key_id: str
    public_key_fingerprint: str
    zip_bytes: bytes
    artifact_count: int
    raw_telemetry_count: int
    timeline_event_count: int
    snapshot_count: int


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return normalize_utc_dt(obj).isoformat()
    if isinstance(obj, uuid.UUID):
        return str(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _parse_s3_uri(uri: str, *, expected_project_id: str | None = None) -> tuple[str, str]:
    if not uri.startswith("s3://"):
        raise SnapshotEvidenceMissingError(f"Invalid snapshot URI scheme: {uri!r}")
    rest = uri[len("s3://") :]
    if "/" not in rest:
        raise SnapshotEvidenceMissingError(f"Malformed snapshot S3 URI: {uri!r}")
    bucket, key = rest.split("/", 1)
    validate_object_key(key)
    if expected_project_id and not key.startswith(f"projects/{expected_project_id}/"):
        raise SnapshotEvidenceMissingError(
            f"Snapshot object key {key!r} does not match project scope {expected_project_id!r}"
        )
    return bucket, key


async def record_bundle_export_audit(
    session: AsyncSession,
    *,
    actor_id: str,
    exported: ExportedBundle,
    request: AarBundleExportRequest,
) -> None:
    """Persist AuditEventType.AAR_BUNDLE_EXPORTED in caller transaction via flush()."""
    swarm_uuid: uuid.UUID | None = None
    if request.swarm_id:
        try:
            swarm_uuid = uuid.UUID(str(request.swarm_id))
        except ValueError:
            swarm_uuid = None
    session.add(
        AuditEvent(
            event_type=AuditEventType.AAR_BUNDLE_EXPORTED,
            actor_id=actor_id,
            actor_type=ActorType.COMMANDER,
            swarm_instance_id=swarm_uuid,
            resource_id=exported.bundle_id,
            details={
                "project_id": request.project_id,
                "swarm_id": request.swarm_id,
                "drone_id": request.drone_id,
                "from_ts": request.from_ts.isoformat(),
                "to_ts": request.to_ts.isoformat(),
                "key_id": exported.key_id,
                "artifact_count": exported.artifact_count,
                "snapshot_count": exported.snapshot_count,
            },
        )
    )
    await session.flush()


def _sanitize_filename_stem(raw: str) -> str:
    stem = str(raw).strip()
    if not stem or "/" in stem or "\\" in stem or ".." in stem or "\x00" in stem:
        raise ValueError(f"Unsafe snapshot identifier in archive path: {raw!r}")
    return stem


class MissionBundleExporter:
    """Packages canonical raw tracks, timeline events, corridors, and snapshots into a signed ZIP."""

    def __init__(
        self,
        *,
        minio_store: MinioStore,
        duckdb_runner: DuckdbAarRunner,
        private_key_path: str | Path | None = None,
        private_key_pem: str | bytes | None = None,
        key_id: str | None = None,
        max_window_hours: int | None = None,
        max_bytes: int | None = None,
        max_snapshots: int | None = None,
    ) -> None:
        self.minio_store = minio_store
        self.duckdb_runner = duckdb_runner
        self._explicit_key_path = private_key_path
        self._explicit_key_pem = private_key_pem
        self._explicit_key_id = key_id
        self.max_window_hours = int(
            max_window_hours
            if max_window_hours is not None
            else os.getenv("AAR_EXPORT_MAX_WINDOW_HOURS", "24")
        )
        self.max_bytes = int(
            max_bytes if max_bytes is not None else os.getenv("AAR_EXPORT_MAX_BYTES", "104857600")
        )
        self.max_snapshots = int(
            max_snapshots
            if max_snapshots is not None
            else os.getenv("AAR_EXPORT_MAX_SNAPSHOTS", "500")
        )

    def _load_signing_key(self) -> tuple[Ed25519PrivateKey, str, str]:
        pem_bytes: bytes | None = None
        if self._explicit_key_pem is not None:
            pem_bytes = (
                self._explicit_key_pem.encode("utf-8")
                if isinstance(self._explicit_key_pem, str)
                else self._explicit_key_pem
            )
        elif self._explicit_key_path is not None:
            p = Path(self._explicit_key_path)
            if not p.is_file():
                raise SigningKeyUnavailableError(f"Signing private key file not found: {p}")
            pem_bytes = p.read_bytes()
        else:
            env_pem = os.getenv("AAR_SIGNING_PRIVATE_KEY_PEM", "").strip()
            env_path = os.getenv("AAR_SIGNING_PRIVATE_KEY_PATH", "").strip()
            if env_pem:
                pem_bytes = env_pem.replace("\\n", "\n").encode("utf-8")
            elif env_path:
                p = Path(env_path)
                if not p.is_file():
                    raise SigningKeyUnavailableError(f"Configured signing private key not found: {p}")
                pem_bytes = p.read_bytes()

        if not pem_bytes:
            raise SigningKeyUnavailableError(
                "Ed25519 bundle signing key is not configured (set AAR_SIGNING_PRIVATE_KEY_PATH or AAR_SIGNING_PRIVATE_KEY_PEM)"
            )

        try:
            key = serialization.load_pem_private_key(pem_bytes, password=None)
        except Exception as exc:
            raise SigningKeyUnavailableError(f"Failed to load Ed25519 private key: {exc}") from exc

        if not isinstance(key, Ed25519PrivateKey):
            raise SigningKeyUnavailableError("Configured signing key is not an Ed25519 private key")

        pub_der = key.public_key().public_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        fingerprint = hashlib.sha256(pub_der).hexdigest()
        key_id = (
            self._explicit_key_id
            or os.getenv("AAR_SIGNING_KEY_ID", "").strip()
            or f"ed25519-{fingerprint[:16]}"
        )
        return key, key_id, fingerprint

    async def export_bundle(
        self,
        *,
        request: AarBundleExportRequest,
        exported_by: str,
        corridors: list[CorridorReplayOverlayRecord] | None = None,
    ) -> ExportedBundle:
        """Assemble, snapshot-verify, and sign a Mission Audit Bundle."""
        # 1. Fail closed on signing key availability BEFORE assembling artifacts
        private_key, key_id, pub_fingerprint = self._load_signing_key()

        # 2. Enforce window span guardrail
        from_utc = normalize_utc_dt(request.from_ts)
        to_utc = normalize_utc_dt(request.to_ts)
        if (to_utc - from_utc).total_seconds() > self.max_window_hours * 3600:
            raise BundleLimitExceededError(
                f"Requested export window exceeds max limit of {self.max_window_hours}h; narrow filter range."
            )

        # 3. Extract canonical raw telemetry + deduplicated unified timeline
        raw_telemetry_rows, timeline_rows = await self.duckdb_runner.export_window_records(
            project_id=request.project_id,
            from_ts=from_utc,
            to_ts=to_utc,
            swarm_id=request.swarm_id,
            drone_id=request.drone_id,
        )

        # 4. Discover & verify all referenced snapshots (fail closed on > cap or missing S3 evidence)
        snapshot_refs: dict[str, str] = {}  # archive_path -> s3_uri
        for row in raw_telemetry_rows:
            s_uri = row.get("snapshot_uri")
            if isinstance(s_uri, str) and s_uri.startswith("s3://") and row.get("event_id"):
                stem = _sanitize_filename_stem(row["event_id"])
                snapshot_refs[f"snapshots/detections/{stem}.jpg"] = s_uri

        for ev in timeline_rows:
            s_uri = ev.get("snapshot_uri")
            if isinstance(s_uri, str) and s_uri.startswith("s3://"):
                det_id = ev.get("detection_event_id") or (
                    ev.get("event_id") if ev.get("category") == "detection" else None
                )
                if det_id:
                    stem = _sanitize_filename_stem(det_id)
                    snapshot_refs[f"snapshots/detections/{stem}.jpg"] = s_uri

        corridor_list = list(corridors or [])
        for srv in corridor_list:
            for snap in srv.snapshots:
                s_uri = snap.get("snapshot_uri")
                snap_id = snap.get("snapshot_id")
                if isinstance(s_uri, str) and s_uri.startswith("s3://") and snap_id:
                    stem = _sanitize_filename_stem(snap_id)
                    snapshot_refs[f"snapshots/corridors/{stem}.jpg"] = s_uri

        if len(snapshot_refs) > self.max_snapshots:
            raise BundleLimitExceededError(
                f"Referenced snapshot count ({len(snapshot_refs)}) exceeds max limit {self.max_snapshots}"
            )

        artifacts_bytes: dict[str, bytes] = {}
        running_uncompressed = 0

        for arch_path in sorted(snapshot_refs.keys()):
            s_uri = snapshot_refs[arch_path]
            try:
                bucket, key = _parse_s3_uri(s_uri, expected_project_id=request.project_id)
                if bucket != self.minio_store.SNAPSHOT_BUCKET:
                    raise SnapshotEvidenceMissingError(
                        f"Unauthorized snapshot bucket {bucket!r} for {arch_path}"
                    )
                jpeg_data = await self.minio_store.get_object(bucket, key)
            except ObjectNotFoundError as exc:
                raise SnapshotEvidenceMissingError(
                    f"Missing referenced snapshot evidence in MinIO: {arch_path} ({s_uri})"
                ) from exc
            if not jpeg_data:
                raise SnapshotEvidenceMissingError(
                    f"Empty snapshot evidence in MinIO: {arch_path} ({s_uri})"
                )
            running_uncompressed += len(jpeg_data)
            if running_uncompressed > self.max_bytes:
                raise BundleLimitExceededError(
                    f"Bundle uncompressed payload exceeds AAR_EXPORT_MAX_BYTES={self.max_bytes}"
                )
            artifacts_bytes[arch_path] = jpeg_data

        # 5. Build canonical Parquet & JSON artifacts (raw tracks ONLY; no downsampled duplicate)
        raw_parquet_input = [
            {**r, "timestamp": r.get("timestamp"), "ingested_at": r.get("ingested_at")}
            for r in raw_telemetry_rows
        ]
        artifacts_bytes["tracks/telemetry_raw.parquet"] = write_parquet_bytes(raw_parquet_input)

        evt_parquet_input = [
            {
                "event_id": ev.get("event_id"),
                "source_ts": ev.get("source_ts"),
                "ingest_ts": ev.get("ingest_ts"),
                "project_id": ev.get("project_id"),
                "swarm_id": ev.get("swarm_id"),
                "drone_id": ev.get("drone_id"),
                "category": ev.get("category"),
                "event_type": ev.get("event_type"),
                "actor_id": ev.get("actor_id"),
                "actor_type": ev.get("actor_type"),
                "order_id": ev.get("order_id"),
                "command_id": ev.get("command_id"),
                "detection_event_id": ev.get("detection_event_id"),
                "target_id": ev.get("target_id"),
                "survey_id": ev.get("survey_id"),
                "snapshot_uri": ev.get("snapshot_uri"),
                "summary": ev.get("summary"),
                "payload_json": json.dumps(ev.get("details") or {}, sort_keys=True, default=_json_default),
            }
            for ev in timeline_rows
        ]
        artifacts_bytes["events/timeline_events.parquet"] = write_events_parquet_bytes(evt_parquet_input)
        artifacts_bytes["events/timeline_events.json"] = (
            json.dumps(timeline_rows, indent=2, sort_keys=True, default=_json_default).encode("utf-8")
        )

        if corridor_list:
            artifacts_bytes["corridors/surveys.json"] = (
                json.dumps(
                    [c.model_dump(mode="json") for c in corridor_list],
                    indent=2,
                    sort_keys=True,
                ).encode("utf-8")
            )

        bundle_id = str(uuid.uuid4())
        created_iso = datetime.now(timezone.utc).isoformat()
        metadata = {
            "bundle_id": bundle_id,
            "exported_at": created_iso,
            "exported_by": exported_by,
            "project_id": request.project_id,
            "swarm_id": request.swarm_id,
            "drone_id": request.drone_id,
            "from_ts": from_utc.isoformat(),
            "to_ts": to_utc.isoformat(),
            "key_id": key_id,
            "public_key_fingerprint": pub_fingerprint,
            "digest_algorithm": "SHA-256",
            "signature_algorithm": "Ed25519",
            "counts": {
                "raw_telemetry_rows": len(raw_telemetry_rows),
                "timeline_events": len(timeline_rows),
                "corridor_surveys": len(corridor_list),
                "snapshots": len(snapshot_refs),
            },
        }
        artifacts_bytes["metadata.json"] = (
            json.dumps(metadata, indent=2, sort_keys=True).encode("utf-8")
        )

        # 6. Build canonical manifest.json & sign exact UTF-8 bytes into manifest.sig
        manifest_entries: list[BundleArtifactEntry] = []
        total_uncompressed = 0
        for path in sorted(artifacts_bytes.keys()):
            payload = artifacts_bytes[path]
            total_uncompressed += len(payload)
            if total_uncompressed > self.max_bytes:
                raise BundleLimitExceededError(
                    f"Bundle uncompressed payload exceeds AAR_EXPORT_MAX_BYTES={self.max_bytes}"
                )
            manifest_entries.append(
                BundleArtifactEntry(
                    path=path,
                    sha256=hashlib.sha256(payload).hexdigest(),
                    size_bytes=len(payload),
                )
            )

        manifest = BundleManifest(
            manifest_version="1.0",
            bundle_id=bundle_id,
            created_at=created_iso,
            digest_algorithm="SHA-256",
            signature_algorithm="Ed25519",
            key_id=key_id,
            artifacts=manifest_entries,
        )
        manifest_bytes = json.dumps(
            manifest.model_dump(mode="json"),
            indent=2,
            sort_keys=True,
        ).encode("utf-8")
        sig_bytes = private_key.sign(manifest_bytes)
        manifest_sig_bytes = base64.b64encode(sig_bytes)

        # 7. Package deterministic ZIP archive
        zip_buf = io.BytesIO()
        fixed_dt = (2026, 1, 1, 0, 0, 0)
        with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for path in sorted(artifacts_bytes.keys()):
                zi = zipfile.ZipInfo(path, date_time=fixed_dt)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zout.writestr(zi, artifacts_bytes[path])
            for meta_name, meta_bytes in (("manifest.json", manifest_bytes), ("manifest.sig", manifest_sig_bytes)):
                zi = zipfile.ZipInfo(meta_name, date_time=fixed_dt)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zout.writestr(zi, meta_bytes)

        zip_bytes = zip_buf.getvalue()
        if len(zip_bytes) > self.max_bytes:
            raise BundleLimitExceededError(
                f"Compressed bundle size ({len(zip_bytes)} bytes) exceeds AAR_EXPORT_MAX_BYTES={self.max_bytes}"
            )

        return ExportedBundle(
            bundle_id=bundle_id,
            key_id=key_id,
            public_key_fingerprint=pub_fingerprint,
            zip_bytes=zip_bytes,
            artifact_count=len(manifest_entries),
            raw_telemetry_count=len(raw_telemetry_rows),
            timeline_event_count=len(timeline_rows),
            snapshot_count=len(snapshot_refs),
        )
