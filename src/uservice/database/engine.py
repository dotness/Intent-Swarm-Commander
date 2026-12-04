"""Database engine and session factory."""

import os

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://isc:isc_dev_password@localhost:5432/isc",
)

engine = create_async_engine(DATABASE_URL, echo=False)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def init_db() -> None:
    """Create all tables defined via the declarative base."""
    from src.uservice.database.base import Base  # noqa: F811
    import src.uservice.smeac.models.storage.smeac  # noqa: F401
    import src.uservice.smeac.models.contract.command  # noqa: F401
    import src.uservice.smeac.models.contract.violation  # noqa: F401
    import src.uservice.hitl.models.storage.decision  # noqa: F401
    import src.uservice.operation.models  # noqa: F401
    import src.uservice.operation.audit  # noqa: F401
    import src.uservice.swarm.models.storage.instance  # noqa: F401
    import src.uservice.telemetry.models.storage.live_state  # noqa: F401
    import src.uservice.corridor.models.storage.survey  # noqa: F401
    import src.uservice.analytics.models.storage.outbox  # noqa: F401

    from sqlalchemy import text

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if conn.dialect.name == "postgresql":
            for stmt in (
                "ALTER TABLE hitl_decisions ADD COLUMN IF NOT EXISTS drone_id VARCHAR(64)",
                "ALTER TABLE hitl_decisions ADD COLUMN IF NOT EXISTS detection_event_id VARCHAR(64)",
                "ALTER TABLE hitl_decisions ADD COLUMN IF NOT EXISTS snapshot_url TEXT",
                "ALTER TABLE hitl_decisions ADD COLUMN IF NOT EXISTS target_class VARCHAR(128)",
                "ALTER TABLE hitl_decisions ADD COLUMN IF NOT EXISTS confidence DOUBLE PRECISION",
                "ALTER TABLE swarm_commands ADD COLUMN IF NOT EXISTS survey_params TEXT",
                "ALTER TYPE missiontype ADD VALUE IF NOT EXISTS 'CORRIDOR_SURVEY'",
                "ALTER TYPE auditeventtype ADD VALUE IF NOT EXISTS 'AAR_BUNDLE_EXPORTED'",
            ):
                await conn.execute(text(stmt))


async def get_session() -> AsyncSession:  # type: ignore[misc]
    """Yield a scoped async session for request-level DI."""
    async with async_session() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


get_db = get_session
