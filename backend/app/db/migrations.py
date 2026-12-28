from __future__ import annotations

import logging
from pathlib import Path
from typing import List, Optional

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine import Engine

from app.core.config import BACKEND_DIR
from app.db.session import engine as default_engine

logger = logging.getLogger("zoperator.migrations")

REQUIRED_TABLES = frozenset(
    {
        "alembic_version",
        "tasks",
        "task_execution_steps",
        "execution_logs",
        "workflows",
        "documents",
        "browser_sessions",
        "gmail_tokens",
        "users",
        "generated_files",
    }
)


def run_startup_migrations(target_engine: Optional[Engine] = None) -> List[str]:
    """
    Apply all pending Alembic migrations up to `head` using the exact same
    SQLAlchemy engine/database URL as the application, then verify required tables exist.
    Preserves existing database rows and fails loudly if migration or verification fails.
    """
    active_engine = target_engine or default_engine
    alembic_ini = BACKEND_DIR / "alembic.ini"
    alembic_dir = BACKEND_DIR / "alembic"

    if not alembic_ini.is_file() or not alembic_dir.is_dir():
        msg = f"Alembic configuration not found under '{BACKEND_DIR}'."
        logger.error(msg)
        raise RuntimeError(msg)

    cfg = Config(str(alembic_ini))
    cfg.set_main_option("script_location", str(alembic_dir))
    raw_url = active_engine.url.render_as_string(hide_password=False)
    cfg.set_main_option("sqlalchemy.url", raw_url.replace("%", "%%"))

    logger.info("Running startup Alembic migrations (url=%s)...", active_engine.url)
    try:
        with active_engine.begin() as connection:
            cfg.attributes["connection"] = connection
            command.upgrade(cfg, "head")
    except Exception as exc:
        logger.exception("Startup Alembic migration failed: %s", exc)
        raise

    tables = sorted(sa_inspect(active_engine).get_table_names())
    missing = sorted(REQUIRED_TABLES - set(tables))
    if missing:
        msg = (
            f"Database migration verification failed; missing required tables: {missing}"
        )
        logger.error(msg)
        raise RuntimeError(msg)

    logger.info(
        "Startup Alembic migrations verified at head; %d table(s) present: %s",
        len(tables),
        tables,
    )
    return tables
