"""Transactional outbox ORM model and builder for unified AAR event archival."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from src.uservice.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


def normalize_utc_dt(value: datetime | None) -> datetime:
    """Normalize a datetime to timezone-aware UTC, defaulting to now when None."""
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class AnalyticsEventOutbox(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Durable outbox row flushed to MinIO unified Parquet partitions."""

    __tablename__ = "analytics_event_outbox"
    __table_args__ = (
        Index("ix_outbox_pending", "archived_at", "ingest_ts"),
    )

    event_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    project_id: Mapped[str] = mapped_column(
        String(64), nullable=False, index=True, default="default-theater"
    )
    swarm_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    drone_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    source_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    ingest_ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False, default="system")
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False, default="system")
    order_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    command_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    detection_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    survey_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    snapshot_uri: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


def build_outbox_event(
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
    """Create a normalized AnalyticsEventOutbox ORM entity ready for session.add()."""
    resolved_ingest = normalize_utc_dt(ingest_ts)
    resolved_source = normalize_utc_dt(source_ts) if source_ts is not None else resolved_ingest
    return AnalyticsEventOutbox(
        event_id=event_id or str(uuid.uuid4()),
        project_id=project_id or "default-theater",
        swarm_id=swarm_id,
        drone_id=drone_id,
        category=category,
        event_type=event_type,
        source_ts=resolved_source,
        ingest_ts=resolved_ingest,
        actor_id=actor_id or "system",
        actor_type=actor_type or "system",
        order_id=order_id,
        command_id=command_id,
        detection_event_id=detection_event_id,
        target_id=target_id,
        survey_id=survey_id,
        snapshot_uri=snapshot_uri,
        summary=summary,
        payload_json=json.dumps(payload if payload is not None else {}, default=str),
    )
