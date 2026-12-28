from collections.abc import Generator
import logging
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

logger = logging.getLogger("zoperator.db")


def build_engine(database_url: str, echo: bool = False) -> Engine:
    """Create a SQLAlchemy engine configured for SQLite or PostgreSQL."""
    is_sqlite = database_url.startswith("sqlite")
    if is_sqlite:
        try:
            parsed_url = make_url(database_url)
            if parsed_url.database and parsed_url.database != ":memory:":
                Path(parsed_url.database).parent.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            logger.warning("Could not ensure SQLite parent directory exists: %s", exc)

    connect_args: dict = {"check_same_thread": False} if is_sqlite else {}
    if not is_sqlite and database_url.startswith("postgresql+psycopg"):
        connect_args["connect_timeout"] = 10
        if "supabase.com" in database_url or ":6543" in database_url:
            # PgBouncer transaction pooling compatibility for psycopg3
            connect_args["prepare_threshold"] = None

    engine_kwargs: dict = {
        "echo": echo,
        "pool_pre_ping": is_sqlite,
        "connect_args": connect_args,
    }
    if not is_sqlite:
        engine_kwargs["pool_recycle"] = 300
        engine_kwargs["pool_size"] = 5
        engine_kwargs["max_overflow"] = 5

    engine_instance = create_engine(
        database_url,
        **engine_kwargs,
    )

    if is_sqlite:
        @event.listens_for(engine_instance, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()

    return engine_instance


settings = get_settings()
engine = build_engine(settings.database_url, echo=settings.db_echo)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy session."""
    db = SessionLocal()
    try:
        yield db
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        raise
    finally:
        db.close()


def release_db_session(db: Session) -> None:
    """
    Commit-safe release of an active SQLAlchemy session before long-running
    async browser or LLM operations so its connection returns to QueuePool
    immediately instead of idling in a transaction.
    """
    try:
        if db.in_transaction():
            db.rollback()
    except Exception:
        pass
    try:
        db.close()
    except Exception:
        pass


def check_database_connection(db: Session) -> bool:
    """Return True if the configured database responds to a lightweight ping."""
    try:
        db.execute(text("SELECT 1"))
        return True
    except Exception as exc:
        logger.warning("Database health check failed: %s", exc)
        return False
