"""Transactional outbox helper and background UnifiedEventCompactor to MinIO Parquet."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import io
import logging
import os
import secrets
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.uservice.analytics.models.contract.aar import ArchivalStatusResponse
from src.uservice.analytics.models.storage.outbox import (
    AnalyticsEventOutbox,
    build_outbox_event,
    normalize_utc_dt,
)
from src.uservice.analytics.operations.minio_store import MinioStore

logger = logging.getLogger(__name__)

_EVENTS_PARQUET_SCHEMA = pa.schema(
    [
        ("event_id", pa.string()),
        ("source_ts", pa.timestamp("us", tz="UTC")),
        ("ingest_ts", pa.timestamp("us", tz="UTC")),
        ("project_id", pa.string()),
        ("swarm_id", pa.string()),
        ("drone_id", pa.string()),
        ("category", pa.string()),
        ("event_type", pa.string()),
        ("actor_id", pa.string()),
        ("actor_type", pa.string()),
        ("order_id", pa.string()),
        ("command_id", pa.string()),
        ("detection_event_id", pa.string()),
        ("target_id", pa.string()),
        ("survey_id", pa.string()),
        ("snapshot_uri", pa.string()),
        ("summary", pa.string()),
        ("payload_json", pa.string()),
    ]
)


def enqueue_outbox_event(
    session: AsyncSession,
    *,
    category: str,
    event_type: str,
    actor_id: str,
    actor_type: str = "system",
    summary: str,
    project_id: str = "default-theater",
    swarm_id: str | None = None,
    drone_id: str | None = None,
    source_ts: datetime | None = None,
    ingest_ts: datetime | None = None,
    order_id: str | None = None,
    command_id: str | None = None,
    detection_event_id: str | None = None,
    target_id: str | None = None,
    survey_id: str | None = None,
    snapshot_uri: str | None = None,
    payload: dict[str, Any] | None = None,
    event_id: str | None = None,
) -> AnalyticsEventOutbox:
    """Stage an AnalyticsEventOutbox record in the caller's active database transaction."""
    row = build_outbox_event(
        category=category,
        event_type=event_type,
        actor_id=actor_id,
        actor_type=actor_type,
        summary=summary,
        project_id=project_id,
        swarm_id=swarm_id,
        drone_id=drone_id,
        source_ts=source_ts,
        ingest_ts=ingest_ts,
        order_id=order_id,
        command_id=command_id,
        detection_event_id=detection_event_id,
        target_id=target_id,
        survey_id=survey_id,
        snapshot_uri=snapshot_uri,
        payload=payload,
        event_id=event_id,
    )
    session.add(row)
    return row


def _coerce_utc_ts(val: Any) -> datetime:
    if isinstance(val, datetime):
        return normalize_utc_dt(val)
    if isinstance(val, str):
        return normalize_utc_dt(datetime.fromisoformat(val.replace("Z", "+00:00")))
    return datetime.now(timezone.utc)


def write_events_parquet_bytes(rows: list[dict[str, Any]]) -> bytes:
    """Serialize unified event dicts into snappy-compressed Apache Parquet bytes."""
    parsed_rows = [
        {
            **r,
            "source_ts": _coerce_utc_ts(r.get("source_ts")),
            "ingest_ts": _coerce_utc_ts(r.get("ingest_ts")),
        }
        for r in rows
    ]
    cols = {field.name: [row.get(field.name) for row in parsed_rows] for field in _EVENTS_PARQUET_SCHEMA}
    table = pa.table(cols, schema=_EVENTS_PARQUET_SCHEMA)
    buf = io.BytesIO()
    pq.write_table(table, buf, compression="snappy")
    return buf.getvalue()


def read_events_parquet_bytes(data: bytes) -> list[dict[str, Any]]:
    """Deserialize unified events Parquet bytes into Python dicts with UTC ISO strings."""
    table = pq.read_table(io.BytesIO(data))
    rows = table.to_pylist()
    for r in rows:
        for col in ("source_ts", "ingest_ts"):
            if isinstance(r.get(col), datetime):
                r[col] = normalize_utc_dt(r[col]).isoformat()
    return rows


class UnifiedEventCompactor:
    """Micro-batch compactor flushing AnalyticsEventOutbox rows every 5-15s to MinIO."""

    def __init__(
        self,
        session_factory: Any,
        minio_store: MinioStore | None = None,
        flush_interval_s: float | None = None,
        max_batch_size: int | None = None,
    ) -> None:
        interval = float(
            flush_interval_s
            if flush_interval_s is not None
            else os.getenv("EVENT_COMPACTOR_INTERVAL_S", "10")
        )
        if interval < 5.0 or interval > 15.0:
            raise ValueError(
                f"EVENT_COMPACTOR_INTERVAL_S must be within [5, 15] seconds, got {interval}"
            )
        self.session_factory = session_factory
        self.minio_store = minio_store or MinioStore()
        self.flush_interval_s = interval
        self.max_batch_size = int(
            max_batch_size
            if max_batch_size is not None
            else os.getenv("EVENT_COMPACTOR_BATCH_SIZE", "500")
        )
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self.consecutive_failures: int = 0
        self.last_flush_utc: datetime | None = None
        self.last_error: str | None = None
        self._failures_by_project: dict[str, int] = {}
        self._last_flush_by_project: dict[str, datetime] = {}
        self._last_error_by_project: dict[str, str] = {}

    def start(self) -> None:
        """Start the background event compaction loop."""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("UnifiedEventCompactor started (interval=%.1fs)", self.flush_interval_s)

    async def stop(self) -> None:
        """Stop the background loop and perform one final best-effort flush."""
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        try:
            await self.flush()
        except Exception as exc:
            logger.error("UnifiedEventCompactor shutdown flush failed: %s", exc)

    async def _run_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self.flush_interval_s)
            try:
                await self.flush()
            except Exception as exc:
                self.consecutive_failures += 1
                self.last_error = str(exc)
                logger.error("UnifiedEventCompactor cycle error: %s", exc)

    @staticmethod
    def _model_to_row(m: AnalyticsEventOutbox) -> dict[str, Any]:
        return {
            "event_id": str(m.event_id),
            "source_ts": normalize_utc_dt(m.source_ts),
            "ingest_ts": normalize_utc_dt(m.ingest_ts),
            "project_id": m.project_id,
            "swarm_id": m.swarm_id,
            "drone_id": m.drone_id,
            "category": m.category,
            "event_type": m.event_type,
            "actor_id": m.actor_id,
            "actor_type": m.actor_type,
            "order_id": m.order_id,
            "command_id": m.command_id,
            "detection_event_id": m.detection_event_id,
            "target_id": m.target_id,
            "survey_id": m.survey_id,
            "snapshot_uri": m.snapshot_uri,
            "summary": m.summary,
            "payload_json": m.payload_json,
        }

    async def flush(self, session: AsyncSession | None = None) -> int:
        """Flush unarchived outbox rows to Hive-partitioned MinIO Parquet files."""
        async with self._lock:
            if session is not None:
                return await self._flush_with_session(session, owns_session=False)
            async with self.session_factory() as owned_session:
                return await self._flush_with_session(owned_session, owns_session=True)

    async def _flush_with_session(self, session: AsyncSession, *, owns_session: bool) -> int:
        stmt = (
            select(AnalyticsEventOutbox)
            .where(AnalyticsEventOutbox.archived_at.is_(None))
            .order_by(AnalyticsEventOutbox.ingest_ts.asc())
            .limit(self.max_batch_size)
        )
        pending_models = list((await session.execute(stmt)).scalars().all())
        if not pending_models:
            return 0

        groups: dict[tuple[str, str, str], list[AnalyticsEventOutbox]] = {}
        for m in pending_models:
            src_dt = normalize_utc_dt(m.source_ts)
            swarm_seg = m.swarm_id or "theater"
            key_tuple = (m.project_id, src_dt.strftime("%Y-%m-%d"), swarm_seg)
            groups.setdefault(key_tuple, []).append(m)

        archived_count = 0
        had_failure = False
        now_utc = datetime.now(timezone.utc)
        epoch_ms = int(now_utc.timestamp() * 1000)

        for (project_id, dt_str, swarm_seg), models in groups.items():
            parquet_rows = [self._model_to_row(m) for m in models]
            blob = write_events_parquet_bytes(parquet_rows)
            rand8 = secrets.token_hex(4)
            object_key = (
                f"projects/{project_id}/events/dt={dt_str}/swarm={swarm_seg}/"
                f"{epoch_ms}_{rand8}.parquet"
            )
            try:
                await self.minio_store.put_object(
                    MinioStore.PARQUET_BUCKET,
                    object_key,
                    blob,
                    content_type="application/octet-stream",
                )
            except Exception as exc:
                had_failure = True
                err_msg = str(exc)
                self.consecutive_failures += 1
                self.last_error = err_msg
                self._failures_by_project[project_id] = self._failures_by_project.get(project_id, 0) + 1
                self._last_error_by_project[project_id] = err_msg
                logger.error(
                    "UnifiedEventCompactor failed writing %s (%d rows): %s",
                    object_key,
                    len(models),
                    err_msg,
                )
                for m in models:
                    m.retry_count = int(m.retry_count or 0) + 1
                    m.last_error = err_msg
                continue

            for m in models:
                m.archived_at = now_utc
                m.last_error = None
            self._failures_by_project[project_id] = 0
            self._last_flush_by_project[project_id] = now_utc
            self._last_error_by_project.pop(project_id, None)
            archived_count += len(models)

        if not had_failure and archived_count > 0:
            self.consecutive_failures = 0
            self.last_flush_utc = now_utc
            self.last_error = None

        await session.flush()
        if owns_session:
            await session.commit()
        return archived_count

    async def get_archival_status(
        self,
        session: AsyncSession,
        project_id: str | None = None,
    ) -> ArchivalStatusResponse:
        """Compute pending/failed/stall health metrics over the outbox queue."""
        if project_id:
            failures = self._failures_by_project.get(project_id, 0)
            last_flush = self._last_flush_by_project.get(project_id)
            last_error = self._last_error_by_project.get(project_id)
        else:
            failures = self.consecutive_failures
            last_flush = self.last_flush_utc
            last_error = self.last_error
        return await query_archival_status_db(
            session,
            project_id=project_id,
            consecutive_failures=failures,
            last_flush_utc=last_flush,
            last_error=last_error,
        )


async def query_archival_status_db(
    session: AsyncSession,
    *,
    project_id: str | None = None,
    consecutive_failures: int = 0,
    last_flush_utc: datetime | None = None,
    last_error: str | None = None,
) -> ArchivalStatusResponse:
    """Compute archival lag/stall metrics from AnalyticsEventOutbox rows."""
    base_filter = [AnalyticsEventOutbox.archived_at.is_(None)]
    if project_id:
        base_filter.append(AnalyticsEventOutbox.project_id == project_id)

    pending_stmt = select(func.count(AnalyticsEventOutbox.id)).where(*base_filter)
    failed_stmt = select(func.count(AnalyticsEventOutbox.id)).where(
        *base_filter,
        AnalyticsEventOutbox.retry_count > 0,
    )
    oldest_stmt = select(func.min(AnalyticsEventOutbox.ingest_ts)).where(*base_filter)

    pending_count = int((await session.execute(pending_stmt)).scalar() or 0)
    failed_count = int((await session.execute(failed_stmt)).scalar() or 0)
    oldest_ts = (await session.execute(oldest_stmt)).scalar()

    oldest_age_s = 0.0
    if oldest_ts is not None:
        now_utc = datetime.now(timezone.utc)
        oldest_age_s = round(
            max(0.0, (now_utc - normalize_utc_dt(oldest_ts)).total_seconds()),
            2,
        )

    stalled = bool(
        consecutive_failures > 0
        or failed_count > 0
        or oldest_age_s > 30.0
    )
    return ArchivalStatusResponse(
        pending_count=pending_count,
        failed_count=failed_count,
        oldest_pending_age_s=oldest_age_s,
        consecutive_failures=consecutive_failures,
        stalled=stalled,
        last_flush_utc=last_flush_utc,
        last_error=last_error,
    )
