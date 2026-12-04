"""Analytics Domain Facade — AAR queries and snapshot retrieval over MinIO."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.uservice.analytics.models.contract.aar import (
    AarBundleExportRequest,
    AarQueryResponse,
    AarQueryType,
    ArchivalStatusResponse,
    CorridorReplayOverlayRecord,
    CorridorReplayOverlayResponse,
    EventCategory,
)
from src.uservice.analytics.operations.bundle_exporter import (
    ExportedBundle,
    MissionBundleExporter,
    record_bundle_export_audit,
)
from src.uservice.analytics.operations.duckdb_runner import DuckdbAarRunner
from src.uservice.analytics.operations.event_compactor import (
    UnifiedEventCompactor,
    query_archival_status_db,
)
from src.uservice.analytics.operations.minio_store import (
    MinioStore,
    ObjectNotFoundError,
    validate_object_key,
)
from src.uservice.base.facade.base import DomainFacade
from src.uservice.corridor.facade.corridor import CorridorFacade
from src.uservice.threat.facade.threat import ThreatFacade, get_default_graph_client


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    if not uri.startswith("s3://"):
        raise ValueError(f"Unsupported snapshot URI scheme: {uri!r}")
    rest = uri[len("s3://") :]
    if "/" not in rest:
        raise ValueError(f"Malformed snapshot S3 URI: {uri!r}")
    bucket, key = rest.split("/", 1)
    validate_object_key(key)
    return bucket, key


class AnalyticsFacade(DomainFacade):
    """Facade serving analytical AAR queries and evidence snapshot checks."""

    def __init__(
        self,
        session: AsyncSession | None,
        user: dict[str, Any],
        minio_store: MinioStore | None = None,
        graph_client: Any = None,
        event_compactor: UnifiedEventCompactor | None = None,
    ) -> None:
        super().__init__(session=session, user=user)  # type: ignore[arg-type]
        self.minio_store = minio_store or MinioStore()
        self.graph_client = graph_client or get_default_graph_client()
        self.event_compactor = event_compactor
        self.runner = DuckdbAarRunner(minio_store=self.minio_store)

    @classmethod
    async def create(
        cls,
        session: AsyncSession | None,
        user: dict[str, Any],
        minio_store: MinioStore | None = None,
        graph_client: Any = None,
        event_compactor: UnifiedEventCompactor | None = None,
    ) -> "AnalyticsFacade":
        return cls(
            session=session,
            user=user,
            minio_store=minio_store,
            graph_client=graph_client,
            event_compactor=event_compactor,
        )

    async def get_detection_snapshot(
        self,
        event_id: str,
        project_id: str | None = None,
    ) -> bytes:
        """Resolve a detection event's snapshot URI via ThreatFacade and fetch JPEG bytes from MinIO."""
        self.require_scope("analytics:read")
        validate_object_key(event_id)
        resolved_project = project_id or self.user.get("project_id")
        if resolved_project:
            self.assert_project_access(str(resolved_project))

        threat_facade = ThreatFacade(
            session=self.session,
            user=self.user,
            graph_client=self.graph_client,
        )
        det = await threat_facade.get_detection_snapshot_info(
            event_id=event_id,
            project_id=resolved_project,
        )
        if det is None or not det.get("snapshot_uri"):
            raise ObjectNotFoundError(f"Snapshot for detection {event_id} not found")

        det_project_id = str(det.get("project_id") or "")
        if det_project_id:
            self.assert_project_access(det_project_id)

        bucket, key = _parse_s3_uri(str(det["snapshot_uri"]))
        if bucket != self.minio_store.SNAPSHOT_BUCKET:
            raise PermissionError("Unauthorized snapshot bucket reference")
        if det_project_id and not key.startswith(f"projects/{det_project_id}/"):
            raise PermissionError("Snapshot key violates project boundary")
        return await self.minio_store.get_object(bucket, key)

    async def get_archival_status(
        self,
        *,
        project_id: str | None = None,
    ) -> ArchivalStatusResponse:
        """Report unified outbox pending/failed/stall health status."""
        self.require_scope("analytics:read")
        resolved_project = project_id or self.user.get("project_id")
        if resolved_project:
            self.assert_project_access(str(resolved_project))
        elif self.user.get("allowed_projects"):
            raise PermissionError("Explicit project_id required for project-restricted credentials")
        if self.session is None:
            raise RuntimeError("Database session is required for archival status checks")
        if self.event_compactor is not None:
            return await self.event_compactor.get_archival_status(
                self.session, project_id=resolved_project
            )
        return await query_archival_status_db(self.session, project_id=resolved_project)

    async def _enrich_timeline_target_ids(
        self,
        *,
        project_id: str,
        rows: list[dict[str, Any]],
    ) -> None:
        det_ids = [
            str(r["detection_event_id"] or r["event_id"])
            for r in rows
            if not r.get("target_id") and (r.get("detection_event_id") or r.get("category") == "detection")
        ]
        if not det_ids:
            return
        threat_facade = ThreatFacade(
            session=self.session,
            user=self.user,
            graph_client=self.graph_client,
        )
        mapping = await threat_facade.get_target_ids_for_events(
            project_id=project_id,
            event_ids=det_ids,
        )
        if not mapping:
            return
        for row in rows:
            if row.get("target_id"):
                continue
            lookup_id = row.get("detection_event_id") or (
                row.get("event_id") if row.get("category") == "detection" else None
            )
            if lookup_id and str(lookup_id) in mapping:
                row["target_id"] = mapping[str(lookup_id)]

    async def run_aar(
        self,
        *,
        project_id: str = "default-theater",
        query_type: AarQueryType = "summary",
        swarm_id: str | None = None,
        drone_id: str | None = None,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
        limit: int = 2000,
        bucket_seconds: int = 5,
        categories: list[EventCategory] | None = None,
        skew_threshold_s: float = 2.0,
        gap_seconds: float = 60.0,
    ) -> AarQueryResponse:
        """Execute an analytical AAR query scoped strictly by project_id."""
        self.require_scope("analytics:read")
        self.assert_project_access(project_id)
        res = await self.runner.execute_aar(
            project_id=project_id,
            query_type=query_type,
            swarm_id=swarm_id,
            drone_id=drone_id,
            from_ts=from_ts,
            to_ts=to_ts,
            limit=limit,
            bucket_seconds=bucket_seconds,
            categories=categories,
            skew_threshold_s=skew_threshold_s,
            gap_seconds=gap_seconds,
        )
        if query_type == "timeline" and res.get("rows") and self.graph_client is not None:
            await self._enrich_timeline_target_ids(project_id=project_id, rows=res["rows"])
        return AarQueryResponse(**res)

    async def get_corridor_replay_overlays(
        self,
        *,
        project_id: str = "default-theater",
        swarm_id: str | None = None,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
    ) -> CorridorReplayOverlayResponse:
        """Delegate Replay corridor overlay listing through CorridorFacade (`analytics:read`)."""
        import uuid as _uuid

        self.require_scope("analytics:read")
        self.assert_project_access(project_id)
        if self.session is None:
            raise RuntimeError("Database session is required for corridor replay overlays")
        corridor_facade = CorridorFacade(
            session=self.session,
            user=self.user,
            minio_store=self.minio_store,
        )
        swarm_uuid = _uuid.UUID(swarm_id) if swarm_id else None
        raw_surveys = await corridor_facade.list_replay_overlays(
            project_id=project_id,
            swarm_id=swarm_uuid,
            from_ts=from_ts,
            to_ts=to_ts,
        )
        records = [CorridorReplayOverlayRecord(**r) for r in raw_surveys]
        return CorridorReplayOverlayResponse(project_id=project_id, surveys=records)

    async def get_corridor_snapshot_image(
        self,
        *,
        project_id: str,
        survey_id: str,
        snapshot_id: str,
    ) -> bytes:
        """Delegate Replay corridor snapshot retrieval through CorridorFacade (`analytics:read`)."""
        import uuid as _uuid

        self.require_scope("analytics:read")
        self.assert_project_access(project_id)
        if self.session is None:
            raise RuntimeError("Database session is required for corridor snapshot retrieval")
        corridor_facade = CorridorFacade(
            session=self.session,
            user=self.user,
            minio_store=self.minio_store,
        )
        return await corridor_facade.get_snapshot_image_for_replay(
            project_id=project_id,
            survey_id=_uuid.UUID(survey_id),
            snapshot_id=_uuid.UUID(snapshot_id),
        )

    async def export_mission_bundle(
        self,
        body: AarBundleExportRequest,
    ) -> ExportedBundle:
        """Export an Ed25519-signed Mission Audit Bundle and record an AuditEvent."""
        self.require_scope("analytics:read")
        self.assert_project_access(body.project_id)

        corridors_resp = await self.get_corridor_replay_overlays(
            project_id=body.project_id,
            swarm_id=body.swarm_id,
            from_ts=body.from_ts,
            to_ts=body.to_ts,
        )
        exporter = MissionBundleExporter(
            minio_store=self.minio_store,
            duckdb_runner=self.runner,
        )
        actor_id = str(self.user.get("sub") or "analyst")
        exported = await exporter.export_bundle(
            request=body,
            exported_by=actor_id,
            corridors=corridors_resp.surveys,
        )

        if self.session is None:
            raise RuntimeError("Database session is required to record audit export")
        await record_bundle_export_audit(
            self.session,
            actor_id=actor_id,
            exported=exported,
            request=body,
        )
        return exported
