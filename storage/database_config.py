"""Repository-rooted SQLite configuration shared by FOBE services."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ASSET_DB = REPOSITORY_ROOT / "data" / "asset_sync.db"


def repository_path(value: str | Path) -> Path:
    """Resolve relative runtime configuration from the repository root."""
    path = Path(value)
    return (path if path.is_absolute() else REPOSITORY_ROOT / path).resolve()


def asset_database_path(value: str | Path | None = None) -> Path:
    """Return the configured inventory database, defaulting to ``data/asset_sync.db``."""
    return repository_path(value if value is not None else os.getenv("FOBE_ASSET_DB", DEFAULT_ASSET_DB))


def connect_sqlite(path: str | Path, *, readonly: bool = False, timeout: float = 10.0) -> sqlite3.Connection:
    """Open SQLite without changing journal mode and always enforce foreign keys."""
    database = repository_path(path)
    if readonly:
        connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=timeout)
    else:
        connection = sqlite3.connect(database, timeout=timeout)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection
