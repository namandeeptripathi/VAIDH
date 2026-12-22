"""SQLAlchemy 2.x database engine and session management."""

from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import ProductionConfigurationError, get_settings


class Base(DeclarativeBase):
    pass


def _configure_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys = ON;")
    cursor.execute("PRAGMA journal_mode = WAL;")
    cursor.execute("PRAGMA busy_timeout = 5000;")
    cursor.close()


def normalize_database_url(database_url: str) -> str:
    """Normalize legacy PostgreSQL URL schemes to the psycopg v3 SQLAlchemy dialect.

    Preserves credentials, percent-encoding, host, port, path, and query parameters verbatim.
    """
    raw = (database_url or "").strip()
    lower = raw.lower()
    if lower.startswith("postgres://"):
        return "postgresql+psycopg://" + raw[len("postgres://") :]
    if lower.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw[len("postgresql://") :]
    return raw


def create_db_engine(database_url: str | None = None) -> Engine:
    settings = get_settings()
    url = normalize_database_url(database_url or settings.database_url)
    url_lower = url.strip().lower()
    if settings.env == "production" and url_lower.startswith("sqlite"):
        raise ProductionConfigurationError(
            "SQLite is not allowed when VAIDH_ENV=production. Configure VAIDH_DATABASE_URL "
            "with a production database (e.g. PostgreSQL)."
        )
    if url_lower.startswith("sqlite"):
        eng = create_engine(
            url,
            connect_args={"check_same_thread": False},
            future=True,
        )
        event.listen(eng, "connect", _configure_sqlite_pragmas)
        return eng

    connect_args = {"connect_timeout": 10} if url_lower.startswith("postgresql") else {}
    return create_engine(
        url,
        connect_args=connect_args,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        pool_recycle=1800,
        pool_timeout=30,
        future=True,
    )


engine = create_db_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
