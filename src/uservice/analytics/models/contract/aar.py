"""Pydantic contract schemas for DuckDB / OLAP After-Action Review (AAR) queries."""

from __future__ import annotations

from datetime import datetime
import re
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from src.uservice.base.models.api.base import BaseModel

PROJECT_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

AarQueryType = Literal[
    "summary",
    "trajectory",
    "battery_decay",
    "detections",
    "track",
    "windows",
    "timeline",
]
EventCategory = Literal["detection", "hitl", "order", "command", "verdict", "corridor"]
ALLOWED_BUCKET_SECONDS = frozenset({1, 2, 5, 10, 30, 60})


class AarQueryRequest(BaseModel):
    project_id: str = Field(default="default-theater", min_length=1, max_length=64)
    query_type: AarQueryType = "summary"
    swarm_id: str | None = None
    drone_id: str | None = None
    from_ts: datetime | None = None
    to_ts: datetime | None = None
    limit: int = Field(default=2000, ge=1, le=20000)
    bucket_seconds: int = Field(default=5)
    categories: list[EventCategory] | None = None
    skew_threshold_s: float = Field(default=2.0, gt=0.0, le=300.0)
    gap_seconds: float = Field(default=60.0, ge=5.0, le=3600.0)

    @field_validator("project_id")
    @classmethod
    def _validate_project_slug(cls, v: str) -> str:
        if not PROJECT_SLUG_RE.match(v):
            raise ValueError("Invalid project_id slug")
        return v

    @field_validator("bucket_seconds")
    @classmethod
    def _validate_bucket_seconds(cls, v: int) -> int:
        if v not in ALLOWED_BUCKET_SECONDS:
            raise ValueError(
                f"bucket_seconds must be one of {sorted(ALLOWED_BUCKET_SECONDS)}"
            )
        return v

    @model_validator(mode="after")
    def _validate_window_bounds(self) -> "AarQueryRequest":
        if self.from_ts is not None and self.to_ts is not None and self.from_ts > self.to_ts:
            raise ValueError("from_ts must be less than or equal to to_ts")
        return self


class AarQueryResponse(BaseModel):
    project_id: str
    query_type: AarQueryType
    execution_ms: float
    row_count: int
    rows: list[dict[str, Any]] = Field(default_factory=list)
    engine: str = "duckdb"
    has_more: bool = False
    next_from_ts: datetime | None = None
    window_start_ts: datetime | None = None
    window_end_ts: datetime | None = None


class ArchivalStatusResponse(BaseModel):
    pending_count: int = 0
    failed_count: int = 0
    oldest_pending_age_s: float = 0.0
    consecutive_failures: int = 0
    stalled: bool = False
    last_flush_utc: datetime | None = None
    last_error: str | None = None


class CorridorReplayOverlayRecord(BaseModel):
    survey_id: str
    project_id: str
    swarm_id: str
    smeac_order_id: str | None = None
    command_id: str | None = None
    lead_scout_drone_id: str
    staging_hold_drone_ids: list[str] = Field(default_factory=list)
    corridor_descriptor: str
    requested_distance_m: float
    surveyed_distance_m: float = 0.0
    return_to_origin: bool = True
    min_altitude_m: float | None = None
    max_altitude_m: float | None = None
    status: str
    phase: str
    completion_reason: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    origin_pose: dict[str, Any] | None = None
    discovered_path: list[dict[str, Any]] = Field(default_factory=list)
    snapshots: list[dict[str, Any]] = Field(default_factory=list)
    findings: list[dict[str, Any]] = Field(default_factory=list)
    unexplored_branches: list[dict[str, Any]] = Field(default_factory=list)


class CorridorReplayOverlayResponse(BaseModel):
    project_id: str
    surveys: list[CorridorReplayOverlayRecord] = Field(default_factory=list)


class AarBundleExportRequest(BaseModel):
    project_id: str = Field(default="default-theater", min_length=1, max_length=64)
    swarm_id: str | None = None
    drone_id: str | None = None
    from_ts: datetime
    to_ts: datetime

    @field_validator("project_id")
    @classmethod
    def _validate_export_project_slug(cls, v: str) -> str:
        if not PROJECT_SLUG_RE.match(v):
            raise ValueError("Invalid project_id slug")
        return v

    @model_validator(mode="after")
    def _validate_window(self) -> "AarBundleExportRequest":
        if self.from_ts >= self.to_ts:
            raise ValueError("from_ts must be strictly less than to_ts")
        return self


class BundleArtifactEntry(BaseModel):
    path: str
    sha256: str
    size_bytes: int


class BundleManifest(BaseModel):
    manifest_version: str = "1.0"
    bundle_id: str
    created_at: str
    digest_algorithm: str = "SHA-256"
    signature_algorithm: str = "Ed25519"
    key_id: str
    artifacts: list[BundleArtifactEntry] = Field(default_factory=list)


class BundleVerificationError(BaseModel):
    code: str
    path: str | None = None
    detail: str


class BundleVerificationResult(BaseModel):
    valid: bool
    bundle_path: str
    bundle_id: str | None = None
    signature_valid: bool = False
    verified_artifact_count: int = 0
    errors: list[BundleVerificationError] = Field(default_factory=list)
