from typing import AsyncGenerator
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from adapters.storage.base_model import Base
from core.config import settings
from core.logger import get_logger

logger = get_logger("storage")

engine = create_async_engine(
    settings.storage.database_url,
    echo=False,
    future=True
)

async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False
)

async def init_db() -> None:
    """Initialize database tables and apply safe incremental SQLite migrations."""
    import modules.link_curator.models  # noqa: F401
    import modules.reminders.models  # noqa: F401
    from sqlalchemy import text

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

        # Safe migration: add 'profile' column to existing reminders table if missing
        cols_res = await conn.execute(text("PRAGMA table_info(reminders)"))
        col_names = {row[1] for row in cols_res.fetchall()}
        if "profile" not in col_names:
            await conn.execute(
                text("ALTER TABLE reminders ADD COLUMN profile VARCHAR(24) NOT NULL DEFAULT 'all'")
            )
            logger.info("Migrated reminders table: added 'profile' column (default='all').")

        # Seed default planner_settings ('active_mode' & 'active_semester') if not yet set
        await conn.execute(
            text(
                "INSERT OR IGNORE INTO planner_settings (key, value) "
                "VALUES ('active_mode', 'liburan')"
            )
        )
        await conn.execute(
            text(
                "INSERT OR IGNORE INTO planner_settings (key, value) "
                "VALUES ('active_semester', 'sem1')"
            )
        )
    logger.info("Database tables initialized successfully.")

async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """Dependency helper for acquiring async db session."""
    async with async_session_factory() as session:
        try:
            yield session
        finally:
            await session.close()
