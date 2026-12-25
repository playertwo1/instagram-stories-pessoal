"""Shared SQLite test helpers for legacy schema migration tests."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

LEGACY_SCHEMA_SQL = """
CREATE TABLE videos (
    id INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL
);
CREATE TABLE cycles (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE TABLE cycle_items (
    cycle_id INTEGER NOT NULL REFERENCES cycles(id),
    video_id INTEGER NOT NULL REFERENCES videos(id),
    position INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','claimed','posted','skipped')),
    posted_at TEXT,
    PRIMARY KEY(cycle_id, video_id)
);
CREATE TABLE attempts (
    id INTEGER PRIMARY KEY,
    local_day TEXT NOT NULL,
    cycle_id INTEGER NOT NULL,
    video_id INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('claimed','posted','failed','unknown')),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    story_pk TEXT,
    error TEXT
);
"""


def create_legacy_db(
    path: Path,
    seed_statements: Sequence[str | tuple[str, Sequence[Any]]] = (),
) -> Path:
    """Create a legacy SQLite database without migrated columns and optionally seed rows."""
    raw = sqlite3.connect(str(path))
    try:
        raw.executescript(LEGACY_SCHEMA_SQL)
        for stmt in seed_statements:
            if isinstance(stmt, str):
                raw.execute(stmt)
            else:
                sql, params = stmt
                raw.execute(sql, params)
        raw.commit()
    finally:
        raw.close()
    return path
