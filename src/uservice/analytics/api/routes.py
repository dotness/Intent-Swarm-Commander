"""Analytics and authenticated MinIO snapshot proxy REST API routes."""

from __future__ import annotations

from datetime import datetime
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.uservice.analytics.facade.analytics import AnalyticsFacade
from src.uservice.analytics.models.contract.aar import (
    AarBundleExportRequest,
    AarQueryRequest,
    AarQueryResponse,
    AarQueryType,
    ArchivalStatusResponse,
    CorridorReplayOverlayResponse,
    EventCategory,
)
from src.uservice.analytics.operations.bundle_exporter import (
    BundleLimitExceededError,
    SigningKeyUnavailableError,
    SnapshotEvidenceMissingError,
)
from src.uservice.analytics.operations.minio_store import ObjectNotFoundError
from src.uservice.base.errors import ResourceDoesNotExist
from src.uservice.base.models.api.response import Response as ApiResponse
from src.uservice.database.engine import get_db
from src.uservice.security.middleware import require_scopes

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Analytics"])


@router.get("/analytics/detections/{event_id}/snapshot")
async def get_detection_snapshot(
    request: Request,
    event_id: str,
    project_id: str | None = Query(default=None),
    user: dict = Depends(require_scopes(["analytics:read"])),
    session: AsyncSession = Depends(get_db),
):
    """Fetch cropped JPEG evidence for a detection event exclusively via MinIO backend proxy."""
    facade = await AnalyticsFacade.create(
        session=session,
        user=user,
        minio_store=getattr(request.app.state, "minio_store", None),
        graph_client=getattr(request.app.state, "memgraph_client", None),
    )

    try:
        image_bytes = await facade.get_detection_snapshot(event_id=event_id, project_id=project_id)
    except ObjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return Response(
        content=image_bytes,
        media_type="image/jpeg",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=300",
        },
    )


@router.get("/analytics/archival/status")
async def get_archival_status(
    request: Request,
    project_id: str | None = Query(default=None),
    user: dict = Depends(require_scopes(["analytics:read"])),
    session: AsyncSession = Depends(get_db),
):
    """Report outbox archival lag and stall status forReplay health badges."""
    facade = await AnalyticsFacade.create(
        session=session,
        user=user,
        minio_store=getattr(request.app.state, "minio_store", None),
        event_compactor=getattr(request.app.state, "event_compactor", None),
    )
    try:
        status = await facade.get_archival_status(project_id=project_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return ApiResponse[ArchivalStatusResponse].create(data=status)


@router.get("/analytics/replay/corridors")
async def get_replay_corridor_overlays(
    request: Request,
    project_id: str = Query(default="default-theater"),
    swarm_id: str | None = Query(default=None),
    from_ts: datetime | None = Query(default=None),
    to_ts: datetime | None = Query(default=None),
    user: dict = Depends(require_scopes(["analytics:read"])),
    session: AsyncSession = Depends(get_db),
):
    """Fetch corridor survey 3D paths, findings, and Replay snapshot URLs for theater."""
    facade = await AnalyticsFacade.create(
        session=session,
        user=user,
        minio_store=getattr(request.app.state, "minio_store", None),
    )
    try:
        data = await facade.get_corridor_replay_overlays(
            project_id=project_id,
            swarm_id=swarm_id,
            from_ts=from_ts,
            to_ts=to_ts,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ApiResponse[CorridorReplayOverlayResponse].create(data=data)


@router.get("/analytics/replay/corridors/{survey_id}/snapshots/{snapshot_id}")
async def get_replay_corridor_snapshot(
    request: Request,
    survey_id: str,
    snapshot_id: str,
    project_id: str = Query(default="default-theater"),
    user: dict = Depends(require_scopes(["analytics:read"])),
    session: AsyncSession = Depends(get_db),
):
    """BFF proxy streaming corridor survey snapshot JPEG authorized by analytics:read."""
    facade = await AnalyticsFacade.create(
        session=session,
        user=user,
        minio_store=getattr(request.app.state, "minio_store", None),
    )
    try:
        image_bytes = await facade.get_corridor_snapshot_image(
            project_id=project_id,
            survey_id=survey_id,
            snapshot_id=snapshot_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ResourceDoesNotExist, ObjectNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return Response(
        content=image_bytes,
        media_type="image/jpeg",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/analytics/aar/export")
async def export_aar_audit_bundle(
    request: Request,
    body: AarBundleExportRequest,
    user: dict = Depends(require_scopes(["analytics:read"])),
    session: AsyncSession = Depends(get_db),
):
    """Export a tamper-evident Ed25519-signed Mission Audit Bundle ZIP."""
    facade = await AnalyticsFacade.create(
        session=session,
        user=user,
        minio_store=getattr(request.app.state, "minio_store", None),
        graph_client=getattr(request.app.state, "memgraph_client", None),
        event_compactor=getattr(request.app.state, "event_compactor", None),
    )
    try:
        exported = await facade.export_mission_bundle(body)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except SigningKeyUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except SnapshotEvidenceMissingError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (BundleLimitExceededError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return Response(
        content=exported.zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="isc-audit-bundle-{exported.bundle_id}.zip"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
            "X-Bundle-Id": exported.bundle_id,
            "X-Bundle-Key-Id": exported.key_id,
        },
    )


@router.get("/analytics/aar")
async def get_aar_report(
    request: Request,
    project_id: str = Query(default="default-theater"),
    query_type: AarQueryType = Query(default="summary"),
    swarm_id: str | None = Query(default=None),
    drone_id: str | None = Query(default=None),
    from_ts: datetime | None = Query(default=None),
    to_ts: datetime | None = Query(default=None),
    limit: int = Query(default=2000, ge=1, le=20000),
    bucket_seconds: int = Query(default=5),
    categories: list[EventCategory] | None = Query(default=None),
    skew_threshold_s: float = Query(default=2.0, gt=0.0, le=300.0),
    gap_seconds: float = Query(default=60.0, ge=5.0, le=3600.0),
    user: dict = Depends(require_scopes(["analytics:read"])),
    session: AsyncSession = Depends(get_db),
):
    """Execute sub-2s analytical AAR queries over MinIO Parquet telemetry partitions."""
    facade = await AnalyticsFacade.create(
        session=session,
        user=user,
        minio_store=getattr(request.app.state, "minio_store", None),
        graph_client=getattr(request.app.state, "memgraph_client", None),
        event_compactor=getattr(request.app.state, "event_compactor", None),
    )
    try:
        validated = AarQueryRequest(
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
        data = await facade.run_aar(
            project_id=validated.project_id,
            query_type=validated.query_type,
            swarm_id=validated.swarm_id,
            drone_id=validated.drone_id,
            from_ts=validated.from_ts,
            to_ts=validated.to_ts,
            limit=validated.limit,
            bucket_seconds=validated.bucket_seconds,
            categories=validated.categories,
            skew_threshold_s=validated.skew_threshold_s,
            gap_seconds=validated.gap_seconds,
        )
        arch_status = await facade.get_archival_status(project_id=validated.project_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ApiResponse[AarQueryResponse].create(
        data=data,
        meta={
            "engine": data.engine,
            "has_more": data.has_more,
            "next_from_ts": data.next_from_ts.isoformat() if data.next_from_ts else None,
            "window_start_ts": data.window_start_ts.isoformat() if data.window_start_ts else None,
            "window_end_ts": data.window_end_ts.isoformat() if data.window_end_ts else None,
            "archival_stalled": arch_status.stalled,
        },
    )


@router.post("/analytics/aar")
async def post_aar_report(
    request: Request,
    body: AarQueryRequest,
    user: dict = Depends(require_scopes(["analytics:read"])),
    session: AsyncSession = Depends(get_db),
):
    """Execute parameterized analytical AAR queries over MinIO Parquet telemetry partitions."""
    facade = await AnalyticsFacade.create(
        session=session,
        user=user,
        minio_store=getattr(request.app.state, "minio_store", None),
        graph_client=getattr(request.app.state, "memgraph_client", None),
        event_compactor=getattr(request.app.state, "event_compactor", None),
    )
    try:
        data = await facade.run_aar(
            project_id=body.project_id,
            query_type=body.query_type,
            swarm_id=body.swarm_id,
            drone_id=body.drone_id,
            from_ts=body.from_ts,
            to_ts=body.to_ts,
            limit=body.limit,
            bucket_seconds=body.bucket_seconds,
            categories=body.categories,
            skew_threshold_s=body.skew_threshold_s,
            gap_seconds=body.gap_seconds,
        )
        arch_status = await facade.get_archival_status(project_id=body.project_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ApiResponse[AarQueryResponse].create(
        data=data,
        meta={
            "engine": data.engine,
            "has_more": data.has_more,
            "next_from_ts": data.next_from_ts.isoformat() if data.next_from_ts else None,
            "window_start_ts": data.window_start_ts.isoformat() if data.window_start_ts else None,
            "window_end_ts": data.window_end_ts.isoformat() if data.window_end_ts else None,
            "archival_stalled": arch_status.stalled,
        },
    )
