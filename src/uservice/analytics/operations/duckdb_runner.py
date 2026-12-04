"""Sub-2s Analytical AAR query engine over Hive-partitioned Parquet objects in MinIO."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import re
import tempfile
import time
from typing import Any

import duckdb

from src.uservice.analytics.models.contract.aar import (
    ALLOWED_BUCKET_SECONDS,
    AarQueryType,
    EventCategory,
)
from src.uservice.analytics.operations.minio_store import MinioStore

logger = logging.getLogger(__name__)

_BUCKET_INTERVALS: dict[int, str] = {
    1: "INTERVAL '1 second'",
    2: "INTERVAL '2 seconds'",
    5: "INTERVAL '5 seconds'",
    10: "INTERVAL '10 seconds'",
    30: "INTERVAL '30 seconds'",
    60: "INTERVAL '60 seconds'",
}

_DT_PART_RE = re.compile(r"/dt=(\d{4}-\d{2}-\d{2})(?:/(\d{2}))?(?:/|$)")


def _normalize_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _to_iso_utc(dt: datetime | None) -> str | None:
    norm = _normalize_utc(dt)
    return norm.isoformat() if norm is not None else None


def _normalize_row_values(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        if isinstance(v, datetime):
            out[k] = _normalize_utc(v)
        else:
            out[k] = v
    return out


def _postprocess_timeline_rows(rows: list[dict[str, Any]], project_id: str) -> list[dict[str, Any]]:
    for row in rows:
        raw_payload = row.pop("payload_json", None)
        details: dict[str, Any] = {}
        if isinstance(raw_payload, str) and raw_payload.strip():
            try:
                parsed = json.loads(raw_payload)
                if isinstance(parsed, dict):
                    details = parsed
            except json.JSONDecodeError:
                details = {"raw": raw_payload}
        row["details"] = details

        snap_uri = row.get("snapshot_uri")
        proxy_url: str | None = None
        if isinstance(snap_uri, str) and snap_uri.strip():
            if snap_uri.startswith("/api/v1/"):
                proxy_url = snap_uri
            elif row.get("category") == "detection" and row.get("event_id"):
                proxy_url = (
                    f"/api/v1/analytics/detections/{row['event_id']}/snapshot"
                    f"?project_id={project_id}"
                )
            elif row.get("detection_event_id"):
                proxy_url = (
                    f"/api/v1/analytics/detections/{row['detection_event_id']}/snapshot"
                    f"?project_id={project_id}"
                )
            elif row.get("survey_id") and details.get("snapshot_id"):
                proxy_url = (
                    f"/api/v1/analytics/replay/corridors/{row['survey_id']}/snapshots/"
                    f"{details['snapshot_id']}?project_id={project_id}"
                )
        row["snapshot_proxy_url"] = proxy_url
    return rows


def _key_overlaps_window(
    key: str,
    from_dt: datetime | None,
    to_dt: datetime | None,
    *,
    slack_hours: int = 0,
) -> bool:
    if from_dt is None and to_dt is None:
        return True
    match = _DT_PART_RE.search(key)
    if not match:
        return True
    date_part, hour_part = match.group(1), match.group(2)
    try:
        base_day = datetime.strptime(date_part, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    if hour_part is not None:
        win_start = base_day + timedelta(hours=int(hour_part))
        win_end = win_start + timedelta(hours=1)
    else:
        win_start = base_day
        win_end = base_day + timedelta(days=1)
    if slack_hours > 0:
        win_start -= timedelta(hours=slack_hours)
        win_end += timedelta(hours=slack_hours)
    if from_dt is not None and win_end < from_dt:
        return False
    if to_dt is not None and win_start > to_dt:
        return False
    return True


def _separate_and_prune_keys(
    keys: list[str],
    *,
    swarm_id: str | None,
    from_ts: datetime | None,
    to_ts: datetime | None,
) -> tuple[list[str], list[str]]:
    from_dt = _normalize_utc(from_ts)
    to_dt = _normalize_utc(to_ts)
    telemetry_keys: list[str] = []
    event_keys: list[str] = []

    for key in keys:
        if not key.endswith(".parquet"):
            continue
        if "/events/" in key:
            if _key_overlaps_window(key, from_dt, to_dt, slack_hours=24):
                event_keys.append(key)
            continue
        if swarm_id and "/swarm=" in key and f"/swarm={swarm_id}/" not in key:
            continue
        if _key_overlaps_window(key, from_dt, to_dt, slack_hours=24):
            telemetry_keys.append(key)

    return telemetry_keys, event_keys


class DuckdbAarRunner:
    """Executes sub-2s analytical SQL queries over MinIO telemetry Parquet partitions."""

    def __init__(self, minio_store: MinioStore | None = None) -> None:
        self.minio_store = minio_store or MinioStore()

    async def _list_dt_prefix(
        self,
        dt_pfx: str,
        *,
        swarm_id: str | None,
        filter_swarm: bool,
        max_keys: int | None = None,
    ) -> list[str]:
        if filter_swarm and swarm_id:
            child_prefixes = await self.minio_store.list_prefixes(
                MinioStore.PARQUET_BUCKET, prefix=dt_pfx, delimiter="/"
            )
            if any("/swarm=" in cp for cp in child_prefixes):
                target_swarm_pfx = f"{dt_pfx}swarm={swarm_id}/"
                if target_swarm_pfx not in child_prefixes:
                    return []
                return await self.minio_store.list_objects(
                    MinioStore.PARQUET_BUCKET, prefix=target_swarm_pfx, max_keys=max_keys
                )
        return await self.minio_store.list_objects(
            MinioStore.PARQUET_BUCKET, prefix=dt_pfx, max_keys=max_keys
        )

    async def _discover_partition_keys(
        self,
        *,
        project_id: str,
        query_type: AarQueryType,
        swarm_id: str | None,
        norm_from: datetime | None,
        norm_to: datetime | None,
        need_telemetry: bool,
        need_events: bool,
    ) -> tuple[list[str], list[str]]:
        prefix = f"projects/{project_id}/"
        top_prefixes = await self.minio_store.list_prefixes(
            MinioStore.PARQUET_BUCKET, prefix=prefix, delimiter="/"
        )
        tel_dt_prefixes = sorted(p for p in top_prefixes if "/dt=" in p)
        events_root = f"{prefix}events/"
        has_events_dir = events_root in top_prefixes

        if not tel_dt_prefixes and not has_events_dir:
            keys = await self.minio_store.list_objects(MinioStore.PARQUET_BUCKET, prefix=prefix)
            return _separate_and_prune_keys(
                keys,
                swarm_id=swarm_id,
                from_ts=norm_from,
                to_ts=norm_to,
            )

        evt_dt_prefixes: list[str] = []
        if need_events and has_events_dir:
            evt_dt_prefixes = sorted(
                await self.minio_store.list_prefixes(
                    MinioStore.PARQUET_BUCKET, prefix=events_root, delimiter="/"
                )
            )

        raw_keys: list[str] = []
        is_bounded = norm_from is not None or norm_to is not None

        if is_bounded:
            if need_telemetry:
                matching_tel = [
                    p
                    for p in tel_dt_prefixes
                    if _key_overlaps_window(p, norm_from, norm_to, slack_hours=24)
                ]
                if matching_tel:
                    tel_batches = await asyncio.gather(
                        *(
                            self._list_dt_prefix(p, swarm_id=swarm_id, filter_swarm=True)
                            for p in matching_tel
                        )
                    )
                    for batch in tel_batches:
                        raw_keys.extend(batch)
            if need_events and evt_dt_prefixes:
                matching_evt = [
                    p
                    for p in evt_dt_prefixes
                    if _key_overlaps_window(p, norm_from, norm_to, slack_hours=24)
                ]
                if matching_evt:
                    evt_batches = await asyncio.gather(
                        *(
                            self._list_dt_prefix(p, swarm_id=swarm_id, filter_swarm=False)
                            for p in matching_evt
                        )
                    )
                    for batch in evt_batches:
                        raw_keys.extend(batch)
        elif query_type == "windows":
            collected_tel: list[str] = []
            if need_telemetry:
                for p in reversed(tel_dt_prefixes):
                    batch = await self._list_dt_prefix(
                        p, swarm_id=swarm_id, filter_swarm=True, max_keys=300
                    )
                    if batch:
                        collected_tel.extend(batch)
                        break
                raw_keys.extend(collected_tel)

            if need_events and evt_dt_prefixes:
                if collected_tel:
                    tel_dates = {
                        m.group(1)
                        for k in collected_tel
                        if (m := _DT_PART_RE.search(k)) is not None
                    }
                    overlapping_evt = [
                        p
                        for p in reversed(evt_dt_prefixes)
                        if (m := _DT_PART_RE.search(p)) is not None and m.group(1) in tel_dates
                    ]
                    if overlapping_evt:
                        evt_batches = await asyncio.gather(
                            *(
                                self._list_dt_prefix(
                                    p, swarm_id=swarm_id, filter_swarm=False, max_keys=300
                                )
                                for p in overlapping_evt
                            )
                        )
                        for batch in evt_batches:
                            raw_keys.extend(batch)
                else:
                    for p in reversed(evt_dt_prefixes):
                        batch = await self._list_dt_prefix(
                            p, swarm_id=swarm_id, filter_swarm=False, max_keys=300
                        )
                        if batch:
                            raw_keys.extend(batch)
                            break
        else:
            if need_telemetry and tel_dt_prefixes:
                tel_batches = await asyncio.gather(
                    *(
                        self._list_dt_prefix(p, swarm_id=swarm_id, filter_swarm=True)
                        for p in tel_dt_prefixes
                    )
                )
                for batch in tel_batches:
                    raw_keys.extend(batch)
            if need_events and evt_dt_prefixes:
                evt_batches = await asyncio.gather(
                    *(
                        self._list_dt_prefix(p, swarm_id=swarm_id, filter_swarm=False)
                        for p in evt_dt_prefixes
                    )
                )
                for batch in evt_batches:
                    raw_keys.extend(batch)

        return _separate_and_prune_keys(
            raw_keys,
            swarm_id=swarm_id,
            from_ts=norm_from,
            to_ts=norm_to,
        )

    async def execute_aar(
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
    ) -> dict[str, Any]:
        """Run an isolated OLAP query against Parquet partitions for project_id."""
        if bucket_seconds not in ALLOWED_BUCKET_SECONDS:
            raise ValueError(
                f"bucket_seconds must be one of {sorted(ALLOWED_BUCKET_SECONDS)}"
            )
        norm_from = _normalize_utc(from_ts)
        norm_to = _normalize_utc(to_ts)
        if norm_from is not None and norm_to is not None and norm_from > norm_to:
            raise ValueError("from_ts must be less than or equal to to_ts")

        started = time.perf_counter()

        need_telemetry = query_type in {
            "summary",
            "trajectory",
            "battery_decay",
            "detections",
            "track",
            "windows",
            "timeline",
        }
        need_events = query_type in {"windows", "timeline"}

        telemetry_keys, event_keys = await self._discover_partition_keys(
            project_id=project_id,
            query_type=query_type,
            swarm_id=swarm_id,
            norm_from=norm_from,
            norm_to=norm_to,
            need_telemetry=need_telemetry,
            need_events=need_events,
        )

        target_tel_keys = telemetry_keys if need_telemetry else []
        target_evt_keys = event_keys if need_events else []

        if (not target_tel_keys and not target_evt_keys) or (
            query_type in {"summary", "trajectory", "battery_decay", "detections", "track"}
            and not target_tel_keys
        ):
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            empty_rows = (
                [
                    {
                        "total_events": 0,
                        "unique_swarms": 0,
                        "unique_drones": 0,
                        "detection_count": 0,
                        "replayed_count": 0,
                        "min_battery_pct": None,
                        "avg_alt_m": None,
                        "first_event_ts": None,
                        "last_event_ts": None,
                    }
                ]
                if query_type == "summary"
                else []
            )
            return {
                "project_id": project_id,
                "query_type": query_type,
                "execution_ms": elapsed_ms,
                "row_count": len(empty_rows),
                "rows": empty_rows,
                "engine": "duckdb",
                "has_more": False,
                "next_from_ts": None,
                "window_start_ts": norm_from,
                "window_end_ts": norm_to,
            }

        sem = asyncio.Semaphore(16)

        async def _fetch_blob(key: str) -> bytes:
            async with sem:
                return await self.minio_store.get_object(MinioStore.PARQUET_BUCKET, key)

        tel_blobs: list[bytes] = []
        evt_blobs: list[bytes] = []
        if target_tel_keys:
            tel_blobs = list(
                await asyncio.gather(*(_fetch_blob(key) for key in target_tel_keys))
            )
        if target_evt_keys:
            evt_blobs = list(
                await asyncio.gather(*(_fetch_blob(key) for key in target_evt_keys))
            )

        rows, engine = self._query_native_duckdb(
            tel_blobs=tel_blobs,
            evt_blobs=evt_blobs,
            project_id=project_id,
            query_type=query_type,
            swarm_id=swarm_id,
            drone_id=drone_id,
            from_iso=_to_iso_utc(norm_from),
            to_iso=_to_iso_utc(norm_to),
            limit=limit,
            bucket_seconds=bucket_seconds,
            categories=categories,
            skew_threshold_s=skew_threshold_s,
            gap_seconds=gap_seconds,
        )

        has_more = False
        next_from_ts: datetime | None = None
        if query_type in {"track", "timeline", "trajectory", "battery_decay", "detections", "windows"} and len(rows) > limit:
            has_more = True
            rows = rows[:limit]
            last_row = rows[-1]
            cand = (
                last_row.get("bucket_ts")
                or last_row.get("source_ts")
                or last_row.get("timestamp")
                or last_row.get("window_start_ts")
            )
            if isinstance(cand, datetime):
                next_from_ts = _normalize_utc(cand)

        win_start_ts: datetime | None = norm_from
        win_end_ts: datetime | None = norm_to
        if rows and query_type in {"track", "timeline"}:
            ts_vals = [
                v
                for v in (r.get("bucket_ts") or r.get("source_ts") or r.get("timestamp") for r in rows)
                if isinstance(v, datetime)
            ]
            if ts_vals:
                win_start_ts = win_start_ts or min(ts_vals)
                win_end_ts = win_end_ts or max(ts_vals)

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return {
            "project_id": project_id,
            "query_type": query_type,
            "execution_ms": elapsed_ms,
            "row_count": len(rows),
            "rows": rows,
            "engine": engine,
            "has_more": has_more,
            "next_from_ts": next_from_ts,
            "window_start_ts": win_start_ts,
            "window_end_ts": win_end_ts,
        }

    @staticmethod
    def _build_where_and_params(
        *,
        project_id: str,
        swarm_id: str | None,
        drone_id: str | None,
        from_iso: str | None,
        to_iso: str | None,
        ts_column: str = "timestamp",
        extra_clauses: list[str] | None = None,
    ) -> tuple[str, list[Any]]:
        clauses = ["project_id = ?"]
        params: list[Any] = [project_id]
        if swarm_id:
            clauses.append("swarm_id = ?")
            params.append(swarm_id)
        if drone_id:
            clauses.append("drone_id = ?")
            params.append(drone_id)
        if from_iso:
            clauses.append(f"{ts_column} >= ?")
            params.append(from_iso)
        if to_iso:
            clauses.append(f"{ts_column} <= ?")
            params.append(to_iso)
        if extra_clauses:
            clauses.extend(extra_clauses)
        return " AND ".join(clauses), params

    def _query_native_duckdb(
        self,
        *,
        tel_blobs: list[bytes],
        evt_blobs: list[bytes],
        project_id: str,
        query_type: AarQueryType,
        swarm_id: str | None,
        drone_id: str | None,
        from_iso: str | None,
        to_iso: str | None,
        limit: int,
        bucket_seconds: int = 5,
        categories: list[EventCategory] | None = None,
        skew_threshold_s: float = 2.0,
        gap_seconds: float = 60.0,
    ) -> tuple[list[dict[str, Any]], str]:
        with tempfile.TemporaryDirectory(prefix="isc_duckdb_") as tmpdir:
            tel_paths: list[str] = []
            for idx, blob in enumerate(tel_blobs):
                fp = Path(tmpdir) / f"tel_{idx}.parquet"
                fp.write_bytes(blob)
                tel_paths.append(str(fp))

            evt_paths: list[str] = []
            for idx, blob in enumerate(evt_blobs):
                fp = Path(tmpdir) / f"evt_{idx}.parquet"
                fp.write_bytes(blob)
                evt_paths.append(str(fp))

            con = duckdb.connect(":memory:")
            try:
                has_telemetry = bool(tel_paths)
                has_events = bool(evt_paths)
                has_tel_ingested_at = False
                if has_telemetry:
                    con.execute(
                        "CREATE TEMP TABLE telemetry AS SELECT * FROM read_parquet(?, union_by_name=true)",
                        [tel_paths],
                    )
                    col_rows = con.execute("PRAGMA table_info('telemetry')").fetchall()
                    has_tel_ingested_at = any(r[1] == "ingested_at" for r in col_rows)
                if has_events:
                    con.execute(
                        "CREATE TEMP TABLE unified_events AS SELECT * FROM read_parquet(?, union_by_name=true)",
                        [evt_paths],
                    )

                sql, final_params = self._build_query_sql(
                    query_type=query_type,
                    project_id=project_id,
                    swarm_id=swarm_id,
                    drone_id=drone_id,
                    from_iso=from_iso,
                    to_iso=to_iso,
                    limit=limit + 1,
                    bucket_seconds=bucket_seconds,
                    categories=categories,
                    skew_threshold_s=skew_threshold_s,
                    gap_seconds=gap_seconds,
                    has_telemetry=has_telemetry,
                    has_events=has_events,
                    has_tel_ingested_at=has_tel_ingested_at,
                )
                cur = con.execute(sql, final_params)
                cols = [d[0] for d in cur.description]
                out = [_normalize_row_values(dict(zip(cols, row))) for row in cur.fetchall()]
                if query_type == "timeline":
                    out = _postprocess_timeline_rows(out, project_id)
                return out, "duckdb"
            finally:
                con.close()

    def _build_query_sql(
        self,
        *,
        query_type: AarQueryType,
        project_id: str,
        swarm_id: str | None,
        drone_id: str | None,
        from_iso: str | None,
        to_iso: str | None,
        limit: int,
        bucket_seconds: int,
        categories: list[EventCategory] | None,
        skew_threshold_s: float,
        gap_seconds: float,
        has_telemetry: bool,
        has_events: bool,
        has_tel_ingested_at: bool,
    ) -> tuple[str, list[Any]]:
        if query_type == "track":
            where_sql, params = self._build_where_and_params(
                project_id=project_id,
                swarm_id=swarm_id,
                drone_id=drone_id,
                from_iso=from_iso,
                to_iso=to_iso,
            )
            interval_sql = _BUCKET_INTERVALS[bucket_seconds]
            ingest_expr = (
                "COALESCE(ingested_at, timestamp)"
                if has_tel_ingested_at
                else "timestamp"
            )
            sql = f"""
                SELECT
                    time_bucket({interval_sql}, timestamp) AS bucket_ts,
                    arg_max(timestamp, timestamp) AS source_ts,
                    arg_max({ingest_expr}, timestamp) AS ingest_ts,
                    arg_max(swarm_id, timestamp) AS swarm_id,
                    drone_id,
                    arg_max(lat, timestamp) AS lat,
                    arg_max(lon, timestamp) AS lon,
                    arg_max(alt_m, timestamp) AS alt_m,
                    arg_max(heading_deg, timestamp) AS heading_deg,
                    arg_max(speed_ms, timestamp) AS speed_ms,
                    arg_max(battery_pct, timestamp) AS battery_pct,
                    arg_max(flight_status, timestamp) AS flight_status,
                    arg_max(CAST(replayed AS BOOLEAN), timestamp) AS replayed,
                    COUNT(*) AS sample_count
                FROM telemetry
                WHERE {where_sql}
                GROUP BY bucket_ts, drone_id
                ORDER BY bucket_ts ASC, drone_id ASC
                LIMIT ?
            """
            return sql, [*params, int(limit)]

        if query_type == "windows":
            union_parts: list[str] = []
            union_params: list[Any] = []
            if has_telemetry:
                tel_where, tel_params = self._build_where_and_params(
                    project_id=project_id,
                    swarm_id=swarm_id,
                    drone_id=drone_id,
                    from_iso=from_iso,
                    to_iso=to_iso,
                    ts_column="timestamp",
                )
                union_parts.append(
                    f"""
                    SELECT
                        timestamp AS ts,
                        drone_id,
                        swarm_id,
                        CASE WHEN metric_type = 'detection' THEN 1 ELSE 0 END AS is_det,
                        0 AS is_hitl,
                        1 AS is_tel,
                        0 AS is_evt
                    FROM telemetry
                    WHERE {tel_where}
                    """
                )
                union_params.extend(tel_params)
            if has_events:
                evt_where, evt_params = self._build_where_and_params(
                    project_id=project_id,
                    swarm_id=swarm_id,
                    drone_id=drone_id,
                    from_iso=from_iso,
                    to_iso=to_iso,
                    ts_column="source_ts",
                )
                union_parts.append(
                    f"""
                    SELECT
                        source_ts AS ts,
                        drone_id,
                        swarm_id,
                        0 AS is_det,
                        CASE WHEN category = 'hitl' THEN 1 ELSE 0 END AS is_hitl,
                        0 AS is_tel,
                        1 AS is_evt
                    FROM unified_events
                    WHERE {evt_where}
                    """
                )
                union_params.extend(evt_params)

            union_sql = " UNION ALL ".join(union_parts)
            sql = f"""
                WITH all_samples AS (
                    {union_sql}
                ),
                ordered AS (
                    SELECT
                        *,
                        LAG(ts) OVER (ORDER BY ts ASC) AS prev_ts
                    FROM all_samples
                ),
                flagged AS (
                    SELECT
                        *,
                        CASE
                            WHEN prev_ts IS NULL THEN 1
                            WHEN (epoch(ts) - epoch(prev_ts)) > ? THEN 1
                            ELSE 0
                        END AS is_new_win
                    FROM ordered
                ),
                numbered AS (
                    SELECT
                        *,
                        SUM(is_new_win) OVER (
                            ORDER BY ts ASC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                        ) AS win_id
                    FROM flagged
                )
                SELECT
                    MIN(ts) AS window_start_ts,
                    MAX(ts) AS window_end_ts,
                    ROUND(epoch(MAX(ts)) - epoch(MIN(ts)), 3) AS duration_s,
                    CAST(SUM(is_tel + is_evt) AS BIGINT) AS event_count,
                    CAST(SUM(is_det) AS BIGINT) AS detection_count,
                    CAST(SUM(is_hitl) AS BIGINT) AS hitl_count,
                    COALESCE(
                        LIST(DISTINCT swarm_id ORDER BY swarm_id) FILTER (WHERE swarm_id IS NOT NULL),
                        []
                    ) AS swarm_ids,
                    COALESCE(
                        LIST(DISTINCT drone_id ORDER BY drone_id) FILTER (WHERE drone_id IS NOT NULL),
                        []
                    ) AS drone_ids
                FROM numbered
                GROUP BY win_id
                ORDER BY window_start_ts DESC
                LIMIT ?
            """
            return sql, [*union_params, float(gap_seconds), int(limit)]

        if query_type == "timeline":
            if categories is not None and len(categories) == 0:
                return "SELECT NULL AS event_id WHERE 1 = 0", []

            union_parts: list[str] = []
            union_params: list[Any] = []
            if has_telemetry:
                tel_extra = [
                    "("
                    "metric_type = 'detection' "
                    "OR (metric_type = 'alert' "
                    "AND COALESCE(extra_json, '') LIKE '%edge_autonomous%' "
                    "AND COALESCE(extra_json, '') NOT LIKE '%corridor_%')"
                    ")"
                ]
                tel_where, tel_params = self._build_where_and_params(
                    project_id=project_id,
                    swarm_id=swarm_id,
                    drone_id=drone_id,
                    from_iso=from_iso,
                    to_iso=to_iso,
                    ts_column="timestamp",
                    extra_clauses=tel_extra,
                )
                ingest_expr = (
                    "COALESCE(ingested_at, timestamp)"
                    if has_tel_ingested_at
                    else "timestamp"
                )
                union_parts.append(
                    f"""
                    SELECT
                        2 AS source_priority,
                        CAST(event_id AS VARCHAR) AS event_id,
                        CAST(timestamp AS TIMESTAMPTZ) AS source_ts,
                        CAST({ingest_expr} AS TIMESTAMPTZ) AS ingest_ts,
                        CASE
                            WHEN metric_type = 'detection' THEN 'detection'
                            ELSE 'command'
                        END AS category,
                        CASE
                            WHEN metric_type = 'detection' THEN 'detection'
                            ELSE 'edge_avoidance'
                        END AS event_type,
                        CAST(project_id AS VARCHAR) AS project_id,
                        CAST(swarm_id AS VARCHAR) AS swarm_id,
                        CAST(drone_id AS VARCHAR) AS drone_id,
                        CAST(COALESCE(drone_id, 'edge-telemetry') AS VARCHAR) AS actor_id,
                        'system' AS actor_type,
                        CAST(NULL AS VARCHAR) AS order_id,
                        CAST(mission_id AS VARCHAR) AS command_id,
                        CASE
                            WHEN metric_type = 'detection' THEN CAST(event_id AS VARCHAR)
                            ELSE CAST(NULL AS VARCHAR)
                        END AS detection_event_id,
                        CAST(NULL AS VARCHAR) AS target_id,
                        CAST(NULL AS VARCHAR) AS survey_id,
                        CAST(target_class AS VARCHAR) AS target_class,
                        CAST(confidence AS DOUBLE) AS confidence,
                        CAST(lat AS DOUBLE) AS lat,
                        CAST(lon AS DOUBLE) AS lon,
                        CAST(alt_m AS DOUBLE) AS alt_m,
                        CAST(snapshot_uri AS VARCHAR) AS snapshot_uri,
                        CAST(replayed AS BOOLEAN) AS replayed,
                        CASE
                            WHEN metric_type = 'detection' THEN
                                'Detection: ' || COALESCE(target_class, 'target') || ' by ' || COALESCE(drone_id, 'drone')
                            ELSE
                                'Edge autonomous avoidance alert on ' || COALESCE(drone_id, 'drone')
                        END AS summary,
                        CAST(COALESCE(extra_json, '{{}}') AS VARCHAR) AS payload_json
                    FROM telemetry
                    WHERE {tel_where}
                    """
                )
                union_params.extend(tel_params)

            if has_events:
                evt_where, evt_params = self._build_where_and_params(
                    project_id=project_id,
                    swarm_id=swarm_id,
                    drone_id=drone_id,
                    from_iso=from_iso,
                    to_iso=to_iso,
                    ts_column="source_ts",
                )
                union_parts.append(
                    f"""
                    SELECT
                        1 AS source_priority,
                        CAST(event_id AS VARCHAR) AS event_id,
                        CAST(source_ts AS TIMESTAMPTZ) AS source_ts,
                        CAST(ingest_ts AS TIMESTAMPTZ) AS ingest_ts,
                        CAST(category AS VARCHAR) AS category,
                        CAST(event_type AS VARCHAR) AS event_type,
                        CAST(project_id AS VARCHAR) AS project_id,
                        CAST(swarm_id AS VARCHAR) AS swarm_id,
                        CAST(drone_id AS VARCHAR) AS drone_id,
                        CAST(actor_id AS VARCHAR) AS actor_id,
                        CAST(actor_type AS VARCHAR) AS actor_type,
                        CAST(order_id AS VARCHAR) AS order_id,
                        CAST(command_id AS VARCHAR) AS command_id,
                        CAST(detection_event_id AS VARCHAR) AS detection_event_id,
                        CAST(target_id AS VARCHAR) AS target_id,
                        CAST(survey_id AS VARCHAR) AS survey_id,
                        CAST(NULL AS VARCHAR) AS target_class,
                        CAST(NULL AS DOUBLE) AS confidence,
                        CAST(NULL AS DOUBLE) AS lat,
                        CAST(NULL AS DOUBLE) AS lon,
                        CAST(NULL AS DOUBLE) AS alt_m,
                        CAST(snapshot_uri AS VARCHAR) AS snapshot_uri,
                        FALSE AS replayed,
                        CAST(summary AS VARCHAR) AS summary,
                        CAST(COALESCE(payload_json, '{{}}') AS VARCHAR) AS payload_json
                    FROM unified_events
                    WHERE {evt_where}
                    """
                )
                union_params.extend(evt_params)

            union_sql = " UNION ALL ".join(union_parts)
            cat_clause = ""
            cat_params: list[Any] = []
            if categories:
                placeholders = ", ".join("?" for _ in categories)
                cat_clause = f" AND category IN ({placeholders})"
                cat_params.extend(categories)

            sql = f"""
                WITH combined AS (
                    {union_sql}
                ),
                deduped AS (
                    SELECT
                        *,
                        ROW_NUMBER() OVER (
                            PARTITION BY event_id
                            ORDER BY source_priority ASC, ingest_ts ASC
                        ) AS rn
                    FROM combined
                ),
                enriched AS (
                    SELECT
                        event_id,
                        source_ts,
                        ingest_ts,
                        ROUND(epoch(ingest_ts) - epoch(source_ts), 3) AS skew_s,
                        (ABS(epoch(ingest_ts) - epoch(source_ts)) > ?) AS clock_skew_flagged,
                        category,
                        event_type,
                        project_id,
                        swarm_id,
                        drone_id,
                        actor_id,
                        actor_type,
                        order_id,
                        command_id,
                        detection_event_id,
                        target_id,
                        survey_id,
                        target_class,
                        confidence,
                        lat,
                        lon,
                        alt_m,
                        snapshot_uri,
                        replayed,
                        summary,
                        payload_json
                    FROM deduped
                    WHERE rn = 1 {cat_clause}
                )
                SELECT *
                FROM enriched
                ORDER BY source_ts ASC, ingest_ts ASC, event_id ASC
                LIMIT ?
            """
            return sql, [*union_params, float(skew_threshold_s), *cat_params, int(limit)]

        extra = ["metric_type = 'detection'"] if query_type == "detections" else None
        where_sql, params = self._build_where_and_params(
            project_id=project_id,
            swarm_id=swarm_id,
            drone_id=drone_id,
            from_iso=from_iso,
            to_iso=to_iso,
            extra_clauses=extra,
        )
        return self._select_sql(query_type, where_sql, params, limit)

    async def export_window_records(
        self,
        *,
        project_id: str,
        from_ts: datetime,
        to_ts: datetime,
        swarm_id: str | None = None,
        drone_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Extract canonical raw telemetry rows and unified timeline events for bundle export."""
        norm_from = _normalize_utc(from_ts)
        norm_to = _normalize_utc(to_ts)
        if norm_from is not None and norm_to is not None and norm_from > norm_to:
            raise ValueError("from_ts must be less than or equal to to_ts")

        tel_keys, evt_keys = await self._discover_partition_keys(
            project_id=project_id,
            query_type="timeline",
            swarm_id=swarm_id,
            norm_from=norm_from,
            norm_to=norm_to,
            need_telemetry=True,
            need_events=True,
        )
        if not tel_keys and not evt_keys:
            return [], []

        sem = asyncio.Semaphore(16)

        async def _fetch_blob(key: str) -> bytes:
            async with sem:
                return await self.minio_store.get_object(MinioStore.PARQUET_BUCKET, key)

        tel_blobs = list(await asyncio.gather(*(_fetch_blob(k) for k in tel_keys))) if tel_keys else []
        evt_blobs = list(await asyncio.gather(*(_fetch_blob(k) for k in evt_keys))) if evt_keys else []

        from_iso = _to_iso_utc(norm_from)
        to_iso = _to_iso_utc(norm_to)

        with tempfile.TemporaryDirectory(prefix="isc_export_") as tmpdir:
            tel_paths: list[str] = []
            for idx, blob in enumerate(tel_blobs):
                fp = Path(tmpdir) / f"tel_{idx}.parquet"
                fp.write_bytes(blob)
                tel_paths.append(str(fp))

            evt_paths: list[str] = []
            for idx, blob in enumerate(evt_blobs):
                fp = Path(tmpdir) / f"evt_{idx}.parquet"
                fp.write_bytes(blob)
                evt_paths.append(str(fp))

            con = duckdb.connect(":memory:")
            try:
                has_tel = bool(tel_paths)
                has_evt = bool(evt_paths)
                has_tel_ingested_at = False
                raw_telemetry: list[dict[str, Any]] = []

                if has_tel:
                    con.execute(
                        "CREATE TEMP TABLE telemetry AS SELECT * FROM read_parquet(?, union_by_name=true)",
                        [tel_paths],
                    )
                    col_rows = con.execute("PRAGMA table_info('telemetry')").fetchall()
                    has_tel_ingested_at = any(r[1] == "ingested_at" for r in col_rows)
                    ingest_sel = "COALESCE(ingested_at, timestamp)" if has_tel_ingested_at else "timestamp"
                    where_sql, params = self._build_where_and_params(
                        project_id=project_id,
                        swarm_id=swarm_id,
                        drone_id=drone_id,
                        from_iso=from_iso,
                        to_iso=to_iso,
                    )
                    raw_sql = f"""
                        SELECT
                            event_id,
                            timestamp,
                            {ingest_sel} AS ingested_at,
                            project_id,
                            swarm_id,
                            drone_id,
                            metric_type,
                            lat,
                            lon,
                            alt_m,
                            heading_deg,
                            speed_ms,
                            battery_pct,
                            flight_status,
                            target_class,
                            confidence,
                            snapshot_uri,
                            mission_id,
                            replayed,
                            extra_json
                        FROM telemetry
                        WHERE {where_sql}
                        ORDER BY timestamp ASC, event_id ASC
                    """
                    cur_raw = con.execute(raw_sql, params)
                    cols_raw = [d[0] for d in cur_raw.description]
                    raw_telemetry = [
                        _normalize_row_values(dict(zip(cols_raw, row)))
                        for row in cur_raw.fetchall()
                    ]

                if has_evt:
                    con.execute(
                        "CREATE TEMP TABLE unified_events AS SELECT * FROM read_parquet(?, union_by_name=true)",
                        [evt_paths],
                    )

                tl_sql, tl_params = self._build_query_sql(
                    query_type="timeline",
                    project_id=project_id,
                    swarm_id=swarm_id,
                    drone_id=drone_id,
                    from_iso=from_iso,
                    to_iso=to_iso,
                    limit=200_000,
                    bucket_seconds=5,
                    categories=None,
                    skew_threshold_s=2.0,
                    gap_seconds=60.0,
                    has_telemetry=has_tel,
                    has_events=has_evt,
                    has_tel_ingested_at=has_tel_ingested_at,
                )
                cur_tl = con.execute(tl_sql, tl_params)
                cols_tl = [d[0] for d in cur_tl.description]
                timeline_rows = _postprocess_timeline_rows(
                    [_normalize_row_values(dict(zip(cols_tl, row))) for row in cur_tl.fetchall()],
                    project_id,
                )
                return raw_telemetry, timeline_rows
            finally:
                con.close()

    @staticmethod
    def _select_sql(
        query_type: AarQueryType,
        where_sql: str,
        params: list[Any],
        limit: int,
    ) -> tuple[str, list[Any]]:
        if query_type == "summary":
            sql = f"""
                SELECT
                    COUNT(*) AS total_events,
                    COUNT(DISTINCT swarm_id) AS unique_swarms,
                    COUNT(DISTINCT drone_id) AS unique_drones,
                    SUM(CASE WHEN metric_type = 'detection' THEN 1 ELSE 0 END) AS detection_count,
                    SUM(CASE WHEN CAST(replayed AS INTEGER) = 1 THEN 1 ELSE 0 END) AS replayed_count,
                    MIN(battery_pct) AS min_battery_pct,
                    AVG(alt_m) AS avg_alt_m,
                    MIN(timestamp) AS first_event_ts,
                    MAX(timestamp) AS last_event_ts
                FROM telemetry
                WHERE {where_sql}
            """
            return sql, list(params)

        if query_type == "trajectory":
            sql = f"""
                SELECT event_id, timestamp, swarm_id, drone_id, metric_type,
                       lat, lon, alt_m, heading_deg, speed_ms, replayed
                FROM telemetry
                WHERE {where_sql}
                ORDER BY timestamp ASC
                LIMIT ?
            """
            return sql, [*params, int(limit)]

        if query_type == "battery_decay":
            sql = f"""
                SELECT timestamp, swarm_id, drone_id, battery_pct, alt_m, speed_ms
                FROM telemetry
                WHERE {where_sql}
                ORDER BY timestamp ASC
                LIMIT ?
            """
            return sql, [*params, int(limit)]

        # query_type == "detections"
        sql = f"""
            SELECT event_id, timestamp, swarm_id, drone_id, target_class,
                   confidence, lat, lon, alt_m, snapshot_uri, mission_id, replayed
            FROM telemetry
            WHERE {where_sql}
            ORDER BY timestamp DESC
            LIMIT ?
        """
        return sql, [*params, int(limit)]
