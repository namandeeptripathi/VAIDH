"""Alembic migration environment."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.config import get_settings
from app.db import Base, normalize_database_url
import app.models  # noqa: F401 - register ORM metadata

config = context.config
settings = get_settings()
_normalized_db_url = normalize_database_url(settings.database_url)
# Escape `%` so configparser does not attempt interpolation on URL-encoded passwords.
config.set_main_option("sqlalchemy.url", _normalized_db_url.replace("%", "%%"))

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _sanitize_sqlite_after_migration(connection) -> None:
    """Zero freed pages and truncate WAL files after SQLite schema migrations."""
    autocommit_conn = connection.execution_options(isolation_level="AUTOCOMMIT")
    autocommit_conn.exec_driver_sql("PRAGMA secure_delete = ON;")
    journal_mode = autocommit_conn.exec_driver_sql("PRAGMA journal_mode;").scalar()
    if isinstance(journal_mode, str) and journal_mode.lower() == "wal":
        autocommit_conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE);")
    autocommit_conn.exec_driver_sql("VACUUM;")
    if isinstance(journal_mode, str) and journal_mode.lower() == "wal":
        autocommit_conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE);")


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=url.startswith("sqlite"),
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        is_sqlite = connection.dialect.name == "sqlite"
        if is_sqlite:
            connection.exec_driver_sql("PRAGMA foreign_keys = ON;")
            connection.exec_driver_sql("PRAGMA secure_delete = ON;")
            connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=is_sqlite,
        )
        with context.begin_transaction():
            context.run_migrations()
        connection.commit()
        if is_sqlite:
            _sanitize_sqlite_after_migration(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
