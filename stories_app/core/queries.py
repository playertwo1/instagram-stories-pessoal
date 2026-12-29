"""Consultas SQL compartilhadas, esquema SQLite, controle de fila e parsing de datas UTC."""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import sqlite3
import stat
import threading
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import RuntimeConfig, current_profile_name, get_runtime_config, now_utc

SCHEMA_VERSION = 3
_SCHEMA_CACHE_MAX = 256
_SCHEMA_CACHE_LOCK = threading.Lock()
_SCHEMA_READY_CACHE: dict[str, tuple[int, int, int]] = {}

_POSTED_FOR_DAY_ID_SQL = (
    "SELECT id FROM ("
    "SELECT id FROM attempts WHERE status = 'posted' AND observed_local_day = ? "
    "UNION ALL "
    "SELECT id FROM attempts WHERE status = 'posted' AND observed_local_day IS NULL AND local_day = ? "
    "UNION ALL "
    "SELECT id FROM attempts WHERE status = 'posted' AND observed_local_day IS NULL "
    "AND plausible_end_day IS NOT NULL AND plausible_end_day = ?"
    ") ORDER BY id DESC LIMIT 1"
)


def parse_utc_iso_to_local(iso_utc: str | None, tz_name: str) -> datetime | None:
    """Converte string ISO UTC (com ou sem 'Z') para datetime no fuso informado."""
    if not iso_utc:
        return None
    try:
        dt = datetime.fromisoformat(iso_utc)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(ZoneInfo(tz_name))
    except (ValueError, TypeError, KeyError):
        return None


def utc_to_local_day(iso_utc: str, tz_name: str | None = None) -> str:
    tz = tz_name or get_runtime_config().timezone
    dt = datetime.fromisoformat(iso_utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(ZoneInfo(tz)).date().isoformat()


def format_local_dt(iso_utc: str | None, tz_name: str) -> str | None:
    dt = parse_utc_iso_to_local(iso_utc, tz_name)
    return dt.strftime("%d/%m/%Y %H:%M") if dt is not None else None


def format_local_hhmm(iso_utc: str | None, tz_name: str) -> str | None:
    dt = parse_utc_iso_to_local(iso_utc, tz_name)
    return dt.strftime("%H:%M") if dt is not None else None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy_and_sha256(src: Path, dst: Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Copia `src` para `dst` em blocos de 1 MiB calculando SHA-256 em passagem única."""
    digest = hashlib.sha256()
    try:
        with src.open("rb") as src_fh, dst.open("wb") as dst_fh:
            for chunk in iter(lambda: src_fh.read(chunk_size), b""):
                dst_fh.write(chunk)
                digest.update(chunk)
        shutil.copystat(src, dst)
    except Exception:
        dst.unlink(missing_ok=True)
        raise
    return digest.hexdigest()


def clear_schema_cache() -> None:
    """Limpa o cache em memória de esquemas SQLite inicializados."""
    with _SCHEMA_CACHE_LOCK:
        _SCHEMA_READY_CACHE.clear()


def _is_special_sqlite_path(db_target: Path | str) -> bool:
    raw = str(db_target)
    return raw == "" or raw == ":memory:" or raw.startswith("file:")


def _db_file_identity(db_file: Path | str) -> tuple[str, tuple[int, int, int]] | None:
    if _is_special_sqlite_path(db_file):
        return None
    path_obj = Path(db_file)
    try:
        st = os.stat(path_obj)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    try:
        resolved = str(path_obj.resolve())
    except OSError:
        resolved = str(path_obj)
    return (resolved, (st.st_dev, st.st_ino, st.st_mtime_ns))


def _is_schema_cached(identity: tuple[str, tuple[int, int, int]] | None) -> bool:
    if identity is None:
        return False
    resolved, stat_key = identity
    with _SCHEMA_CACHE_LOCK:
        return _SCHEMA_READY_CACHE.get(resolved) == stat_key


def _record_schema_cached(identity: tuple[str, tuple[int, int, int]] | None) -> None:
    if identity is None:
        return
    resolved, stat_key = identity
    with _SCHEMA_CACHE_LOCK:
        if (
            resolved not in _SCHEMA_READY_CACHE
            and len(_SCHEMA_READY_CACHE) >= _SCHEMA_CACHE_MAX
        ):
            _SCHEMA_READY_CACHE.pop(next(iter(_SCHEMA_READY_CACHE)))
        _SCHEMA_READY_CACHE[resolved] = stat_key


def _apply_schema_and_migrations(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS videos (
            id INTEGER PRIMARY KEY,
            sha256 TEXT NOT NULL UNIQUE,
            filename TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            first_seen_at TEXT NOT NULL,
            file_size INTEGER,
            mtime_ns INTEGER
        );
        CREATE TABLE IF NOT EXISTS cycles (
            id INTEGER PRIMARY KEY,
            started_at TEXT NOT NULL,
            completed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS cycle_items (
            cycle_id INTEGER NOT NULL REFERENCES cycles(id),
            video_id INTEGER NOT NULL REFERENCES videos(id),
            position INTEGER NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending','claimed','posted','skipped')),
            posted_at TEXT,
            PRIMARY KEY(cycle_id, video_id)
        );
        CREATE TABLE IF NOT EXISTS attempts (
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
        CREATE UNIQUE INDEX IF NOT EXISTS uq_one_active_post_per_day
        ON attempts(local_day) WHERE status IN ('claimed', 'posted', 'unknown');
        CREATE TABLE IF NOT EXISTS profile_settings (
            profile TEXT PRIMARY KEY,
            pause_until_day TEXT,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ui_incidents (
            incident_key TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            notified_at TEXT
        );
        CREATE TABLE IF NOT EXISTS sync_metadata (
            id INTEGER PRIMARY KEY CHECK(id = 1),
            last_attempt_at TEXT,
            last_success_at TEXT,
            last_error TEXT,
            stale INTEGER NOT NULL DEFAULT 0
        );
    """)
    existing_video_cols = {
        row["name"] for row in conn.execute("PRAGMA table_info(videos)").fetchall()
    }
    video_migrations = [
        ("file_size", "INTEGER"),
        ("mtime_ns", "INTEGER"),
    ]
    for col_name, col_def in video_migrations:
        if col_name not in existing_video_cols:
            conn.execute(f"ALTER TABLE videos ADD COLUMN {col_name} {col_def}")
    existing_cols = {
        row["name"] for row in conn.execute("PRAGMA table_info(attempts)").fetchall()
    }
    migrations = [
        ("origin", "TEXT NOT NULL DEFAULT 'legacy'"),
        ("observed_at", "TEXT"),
        ("observed_local_day", "TEXT"),
        ("plausible_end_day", "TEXT"),
        ("resolved_at", "TEXT"),
        ("resolution_note", "TEXT"),
        ("framed_copy_sha256", "TEXT"),
        ("framing_mode", "TEXT"),
    ]
    for col_name, col_def in migrations:
        if col_name not in existing_cols:
            conn.execute(f"ALTER TABLE attempts ADD COLUMN {col_name} {col_def}")
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_one_posted_per_observed_day
        ON attempts(observed_local_day)
        WHERE status = 'posted' AND observed_local_day IS NOT NULL
    """)
    secondary_indexes = (
        """
        CREATE INDEX IF NOT EXISTS idx_cycles_open
        ON cycles(id DESC)
        WHERE completed_at IS NULL
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_cycle_items_cycle_pos
        ON cycle_items(cycle_id, position)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_cycle_items_cycle_status_pos
        ON cycle_items(cycle_id, status, position)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_attempts_status_id
        ON attempts(status, id DESC)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_attempts_resolved_at
        ON attempts(resolved_at DESC)
        WHERE resolved_at IS NOT NULL
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_attempts_eff_day_id
        ON attempts(COALESCE(observed_local_day, local_day), id DESC)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_attempts_posted_local_day
        ON attempts(local_day, id DESC)
        WHERE status = 'posted' AND observed_local_day IS NULL
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_attempts_posted_plausible_day
        ON attempts(plausible_end_day, id DESC)
        WHERE status = 'posted' AND observed_local_day IS NULL AND plausible_end_day IS NOT NULL
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_videos_active_id
        ON videos(active, id)
        """,
    )
    for index_ddl in secondary_indexes:
        conn.execute(index_ddl)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()


def database(
    path: Path | None = None, *, config: RuntimeConfig | None = None
) -> sqlite3.Connection:
    cfg = config or get_runtime_config()
    db_file: Path | str = path if path is not None else cfg.db_path
    is_special = _is_special_sqlite_path(db_file)
    if not is_special:
        Path(db_file).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file), timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        identity = None if is_special else _db_file_identity(db_file)
        if _is_schema_cached(identity):
            return conn
        row = conn.execute("PRAGMA user_version").fetchone()
        current_version = int(row[0]) if row is not None else 0
        if current_version >= SCHEMA_VERSION:
            _record_schema_cached(identity)
            return conn
        _apply_schema_and_migrations(conn)
        if not is_special:
            _record_schema_cached(_db_file_identity(db_file))
        return conn
    except Exception:
        conn.close()
        raise


def current_cycle(conn: sqlite3.Connection) -> int | None:
    row = conn.execute(
        "SELECT id FROM cycles WHERE completed_at IS NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return row["id"] if row else None


def finish_cycle_if_done(conn: sqlite3.Connection, cycle_id: int) -> None:
    remaining = conn.execute(
        "SELECT count(*) AS n FROM cycle_items WHERE cycle_id=? AND status IN ('pending', 'claimed')",
        (cycle_id,),
    ).fetchone()["n"]
    if remaining == 0:
        conn.execute(
            "UPDATE cycles SET completed_at=COALESCE(completed_at, ?) WHERE id=?",
            (now_utc(), cycle_id),
        )


def ensure_cycle(conn: sqlite3.Connection) -> int | None:
    current = current_cycle(conn)
    if current is not None:
        return current
    rows = conn.execute("SELECT id FROM videos WHERE active=1 ORDER BY id").fetchall()
    # Uma nova permutação realmente aleatória, persistida no banco para estabilidade.
    ids = [row["id"] for row in rows]
    secrets.SystemRandom().shuffle(ids)
    if not ids:
        return None
    cur = conn.execute("INSERT INTO cycles(started_at) VALUES(?)", (now_utc(),))
    cycle_id = cur.lastrowid
    for position, video_id in enumerate(ids, 1):
        conn.execute(
            "INSERT INTO cycle_items(cycle_id,video_id,position,status) VALUES(?,?,?,'pending')",
            (cycle_id, video_id, position),
        )
    return cycle_id


def next_video(conn: sqlite3.Connection, cycle_id: int):
    return conn.execute(
        """SELECT ci.cycle_id, ci.video_id, v.filename, v.sha256, ci.position, v.file_size, v.mtime_ns
           FROM cycle_items ci JOIN videos v ON v.id=ci.video_id
           WHERE ci.cycle_id=? AND ci.status='pending' AND v.active=1
           ORDER BY ci.position LIMIT 1""",
        (cycle_id,),
    ).fetchone()


def count_active_videos(conn: sqlite3.Connection) -> int:
    """Retorna a quantidade de vídeos únicos ativos no inventário."""
    row = conn.execute("SELECT count(*) AS n FROM videos WHERE active=1").fetchone()
    return int(row["n"]) if row is not None else 0


def list_cycle_items(conn: sqlite3.Connection, cycle_id: int) -> list[sqlite3.Row]:
    """Lista os itens do ciclo ordenados por posição com o nome do arquivo."""
    return conn.execute(
        """SELECT ci.position, ci.status, v.filename
           FROM cycle_items ci JOIN videos v ON v.id=ci.video_id
           WHERE ci.cycle_id=? ORDER BY ci.position""",
        (cycle_id,),
    ).fetchall()


def list_recent_attempts(
    conn: sqlite3.Connection, *, limit: int = 5
) -> list[sqlite3.Row]:
    """Lista as tentativas mais recentes ordenadas do maior ID para o menor."""
    return conn.execute(
        """SELECT a.id, a.local_day, a.status, v.filename, a.story_pk
           FROM attempts a JOIN videos v ON v.id=a.video_id
           ORDER BY a.id DESC LIMIT ?""",
        (limit,),
    ).fetchall()


def get_pause_until(conn: sqlite3.Connection, profile: str | None = None) -> str | None:
    prof = profile or current_profile_name()
    row = conn.execute(
        "SELECT pause_until_day FROM profile_settings WHERE profile=?", (prof,)
    ).fetchone()
    if not row or not row["pause_until_day"]:
        return None
    return str(row["pause_until_day"])


def find_posted_for_day(
    conn: sqlite3.Connection,
    day: str,
    *,
    include_video: bool = False,
) -> sqlite3.Row | None:
    if include_video:
        return conn.execute(
            "SELECT a.*, v.filename "
            "FROM attempts a JOIN videos v ON v.id = a.video_id "
            f"WHERE a.id = ({_POSTED_FOR_DAY_ID_SQL})",
            (day, day, day),
        ).fetchone()
    return conn.execute(
        f"SELECT * FROM attempts WHERE id = ({_POSTED_FOR_DAY_ID_SQL})",
        (day, day, day),
    ).fetchone()


def has_posted_for_day(conn: sqlite3.Connection, day: str) -> bool:
    return find_posted_for_day(conn, day, include_video=False) is not None


def find_stuck_attempt(
    conn: sqlite3.Connection, *, include_video: bool = False
) -> sqlite3.Row | None:
    if include_video:
        return conn.execute(
            """SELECT a.*, v.filename
               FROM attempts a JOIN videos v ON v.id = a.video_id
               WHERE a.status IN ('claimed', 'unknown')
               ORDER BY a.id DESC LIMIT 1"""
        ).fetchone()
    return conn.execute(
        "SELECT id, local_day, status FROM attempts WHERE status IN ('claimed', 'unknown') ORDER BY id DESC LIMIT 1"
    ).fetchone()


def find_resolvable_attempt(
    conn: sqlite3.Connection, attempt_id: int | None = None
) -> sqlite3.Row | None:
    if attempt_id is not None:
        return conn.execute(
            "SELECT * FROM attempts WHERE id=? AND status IN ('claimed', 'unknown')",
            (attempt_id,),
        ).fetchone()
    return conn.execute(
        "SELECT * FROM attempts WHERE status IN ('claimed', 'unknown') ORDER BY id DESC LIMIT 1"
    ).fetchone()


def claim_one(
    conn: sqlite3.Connection,
    day: str,
    scheduled: bool = False,
    *,
    origin: str | None = None,
    started_at: str | None = None,
    profile: str | None = None,
    allow_during_pause: bool = False,
    framed_copy_sha256: str | None = None,
    framing_mode: str | None = None,
):
    """Reserva o próximo vídeo. Se a aplicação cair, a reserva bloqueará novos posts
    até o usuário conferir o Story e resolver o estado incerto.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        stuck = find_stuck_attempt(conn)
        if stuck:
            raise RuntimeError(
                f"Publicação {stuck['id']} ({stuck['local_day']}) "
                f"está {stuck['status']}. Confira no Instagram e use resolve."
            )
        pause_until = get_pause_until(conn, profile=profile)
        if pause_until and day < pause_until:
            if scheduled:
                conn.commit()
                return None
            if not allow_during_pause:
                raise RuntimeError(
                    f"Agendamento pausado até {pause_until}. Confirme explicitamente o envio durante a pausa."
                )
        if has_posted_for_day(conn, day):
            conn.commit()
            return None
        if scheduled:
            existing_today = conn.execute(
                "SELECT id FROM attempts WHERE local_day=? OR observed_local_day=? LIMIT 1",
                (day, day),
            ).fetchone()
            if existing_today:
                # Uma tentativa automática por dia; login falho não gera loop a cada 10 minutos.
                conn.commit()
                return None
        cycle_id = ensure_cycle(conn)
        if cycle_id is None:
            conn.commit()
            return None
        item = next_video(conn, cycle_id)
        if item is None:
            finish_cycle_if_done(conn, cycle_id)
            conn.commit()
            return None
        resolved_origin = origin or ("scheduled" if scheduled else "manual")
        cur = conn.execute(
            """INSERT INTO attempts(
                   local_day, cycle_id, video_id, status, started_at, origin, framed_copy_sha256, framing_mode
               ) VALUES(?,?,?,'claimed',?,?,?,?)""",
            (
                day,
                cycle_id,
                item["video_id"],
                started_at or now_utc(),
                resolved_origin,
                framed_copy_sha256,
                framing_mode,
            ),
        )
        conn.execute(
            "UPDATE cycle_items SET status='claimed' WHERE cycle_id=? AND video_id=? AND status='pending'",
            (cycle_id, item["video_id"]),
        )
        conn.commit()
        return cur.lastrowid, item
    except Exception:
        conn.rollback()
        raise


def mark_result(
    conn: sqlite3.Connection,
    attempt_id: int,
    status: str,
    story_pk: str | None = None,
    error: str | None = None,
    *,
    observed_at: str | None = None,
    observed_local_day: str | None = None,
    plausible_end_day: str | None = None,
    finished_at: str | None = None,
    resolved_at: str | None = None,
    resolution_note: str | None = None,
    timezone_name: str | None = None,
) -> None:
    if status not in ("posted", "failed", "unknown"):
        raise ValueError("Estado inválido")
    with conn:
        attempt = conn.execute(
            "SELECT * FROM attempts WHERE id=?", (attempt_id,)
        ).fetchone()
        if not attempt or attempt["status"] not in ("claimed", "unknown"):
            raise ValueError("Tentativa inexistente ou já resolvida")
        fin_at = finished_at or now_utc()
        obs_at = attempt["observed_at"]
        obs_day = attempt["observed_local_day"]
        plaus_day = (
            plausible_end_day
            if plausible_end_day is not None
            else attempt["plausible_end_day"]
        )
        if status == "posted" and (
            observed_at is not None or observed_local_day is not None
        ):
            obs_at = observed_at or fin_at
            obs_day = observed_local_day or utc_to_local_day(
                obs_at, tz_name=timezone_name
            )
        conn.execute(
            """UPDATE attempts
               SET status=?, finished_at=?, story_pk=?, error=?,
                   observed_at=?, observed_local_day=?, plausible_end_day=?,
                   resolved_at=COALESCE(?, resolved_at),
                   resolution_note=COALESCE(?, resolution_note)
               WHERE id=?""",
            (
                status,
                fin_at,
                story_pk,
                (error or "")[:1000],
                obs_at,
                obs_day,
                plaus_day,
                resolved_at,
                (resolution_note or "")[:500] if resolution_note is not None else None,
                attempt_id,
            ),
        )
        if status == "posted":
            conn.execute(
                "UPDATE cycle_items SET status='posted', posted_at=? WHERE cycle_id=? AND video_id=?",
                (obs_at or fin_at, attempt["cycle_id"], attempt["video_id"]),
            )
            finish_cycle_if_done(conn, attempt["cycle_id"])
        elif status == "failed":
            conn.execute(
                "UPDATE cycle_items SET status='pending' WHERE cycle_id=? AND video_id=?",
                (attempt["cycle_id"], attempt["video_id"]),
            )
        # unknown mantém 'claimed': nenhuma repetição até resolução manual.
