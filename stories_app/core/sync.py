"""Sincronização do Google Drive, inventário local e registro de metadados de sync."""

from __future__ import annotations

import os
import sqlite3
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from stories_app.sanitizer import classify_error

from .config import RuntimeConfig, get_runtime_config, now_utc
from .queries import current_cycle, finish_cycle_if_done, sha256_file


@dataclass
class SyncResult:
    ok: bool
    count: int = 0
    error_code: str | None = None
    error_message: str | None = None
    raw_error: str | None = None


def sync_drive(config: RuntimeConfig | None = None) -> None:
    """Somente Google Drive -> cache reservado. Nunca grava no Drive."""
    cfg = config or get_runtime_config()
    if not cfg.drive_enabled:
        return
    if ":" not in cfg.drive_remote or not cfg.drive_remote.split(":", 1)[1].strip():
        raise RuntimeError(
            "DRIVE_REMOTE precisa apontar para uma pasta, ex: gdrive:InstagramStories/Entrada"
        )
    target = cfg.video_dir.resolve()
    if target != (cfg.root / "data" / "cache").resolve():
        raise RuntimeError("Destino do rclone precisa ser o cache dedicado do projeto.")
    target.mkdir(parents=True, exist_ok=True)
    cmd = [
        "rclone",
        "sync",
        cfg.drive_remote,
        str(target),
        "--include",
        "*.mp4",
        "--include",
        "*.MP4",
        "--retries",
        "1",
        "--transfers",
        "2",
        "--checkers",
        "4",
        "--fast-list",
    ]
    try:
        result = subprocess.run(
            cmd, check=False, text=True, capture_output=True, timeout=1800
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "rclone não encontrado. Instale e coloque rclone.exe no PATH."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Tempo esgotado ao sincronizar Google Drive.") from exc
    if result.returncode != 0:
        raise RuntimeError(
            "Falha no rclone; fila não foi atualizada: " + result.stderr[-800:]
        )


def sync_files(
    conn: sqlite3.Connection,
    folder: Path | None = None,
    *,
    config: RuntimeConfig | None = None,
    sha256_fn: Callable[[Path], str] | None = None,
) -> int:
    """Inventaria arquivos MP4 e mantém o ciclo atual congelado.

    Conteúdo novo só entra na próxima rodada, nunca no meio desta.
    """
    cfg = config or get_runtime_config()
    target_folder = folder or cfg.video_dir
    target_folder.mkdir(parents=True, exist_ok=True)
    hash_file = sha256_fn or sha256_file
    files = sorted(
        (
            p
            for p in target_folder.iterdir()
            if p.is_file() and p.suffix.lower() == ".mp4"
        ),
        key=lambda p: p.name.lower(),
    )
    existing_rows = conn.execute(
        "SELECT id, filename, sha256, active, file_size, mtime_ns FROM videos ORDER BY active DESC, id DESC"
    ).fetchall()
    existing_by_path: dict[tuple[str, int, int], str] = {}
    existing_by_sha: dict[str, sqlite3.Row] = {}
    for row in existing_rows:
        existing_by_sha[row["sha256"]] = row
        if row["file_size"] is not None and row["mtime_ns"] is not None:
            existing_by_path.setdefault(
                (row["filename"], row["file_size"], row["mtime_ns"]), row["sha256"]
            )

    desired_by_sha: dict[str, tuple[str, int, int]] = {}
    for path in files:
        st = os.stat(path)
        file_size = st.st_size
        mtime_ns = st.st_mtime_ns
        digest = existing_by_path.get((path.name, file_size, mtime_ns))
        if digest is None:
            digest = hash_file(path)
        desired_by_sha[digest] = (path.name, file_size, mtime_ns)

    to_deactivate: list[tuple[int]] = [
        (row["id"],)
        for sha, row in existing_by_sha.items()
        if row["active"] and sha not in desired_by_sha
    ]
    seen_at: str | None = None
    to_upsert: list[tuple[str, str, str, int, int]] = []
    for digest, (filename, file_size, mtime_ns) in desired_by_sha.items():
        existing = existing_by_sha.get(digest)
        if (
            existing is None
            or existing["active"] != 1
            or existing["filename"] != filename
            or existing["file_size"] != file_size
            or existing["mtime_ns"] != mtime_ns
        ):
            if seen_at is None:
                seen_at = now_utc()
            to_upsert.append((digest, filename, seen_at, file_size, mtime_ns))

    has_stale_pending = False
    if not to_deactivate:
        cycle_id = current_cycle(conn)
        if cycle_id is not None:
            has_stale_pending = (
                conn.execute(
                    """SELECT 1 FROM cycle_items
                       WHERE cycle_id=? AND status='pending' AND video_id IN
                       (SELECT id FROM videos WHERE active=0)
                       LIMIT 1""",
                    (cycle_id,),
                ).fetchone()
                is not None
            )

    if not to_deactivate and not to_upsert and not has_stale_pending:
        return len(files)

    with conn:
        if to_deactivate:
            conn.executemany(
                "UPDATE videos SET active=0 WHERE id=?",
                to_deactivate,
            )
        if to_upsert:
            conn.executemany(
                """INSERT INTO videos(sha256, filename, active, first_seen_at, file_size, mtime_ns)
                   VALUES(?,?,1,?,?,?) ON CONFLICT(sha256) DO UPDATE
                   SET filename=excluded.filename,
                       active=1,
                       file_size=excluded.file_size,
                       mtime_ns=excluded.mtime_ns""",
                to_upsert,
            )
        if to_deactivate or has_stale_pending:
            cycle_id = current_cycle(conn)
            if cycle_id is not None:
                conn.execute(
                    """UPDATE cycle_items SET status='skipped'
                       WHERE cycle_id=? AND status='pending' AND video_id IN
                       (SELECT id FROM videos WHERE active=0)""",
                    (cycle_id,),
                )
                finish_cycle_if_done(conn, cycle_id)
    return len(files)


def record_sync_status(
    conn: sqlite3.Connection,
    success: bool,
    error: str | None = None,
    *,
    when_utc: str | None = None,
) -> None:
    ts = when_utc or now_utc()
    with conn:
        if success:
            conn.execute(
                """INSERT INTO sync_metadata(id, last_attempt_at, last_success_at, last_error, stale)
                   VALUES(1, ?, ?, NULL, 0)
                   ON CONFLICT(id) DO UPDATE SET
                     last_attempt_at=excluded.last_attempt_at,
                     last_success_at=excluded.last_success_at,
                     last_error=NULL,
                     stale=0""",
                (ts, ts),
            )
        else:
            conn.execute(
                """INSERT INTO sync_metadata(id, last_attempt_at, last_success_at, last_error, stale)
                   VALUES(1, ?, NULL, ?, 1)
                   ON CONFLICT(id) DO UPDATE SET
                     last_attempt_at=excluded.last_attempt_at,
                     last_error=excluded.last_error,
                     stale=1""",
                (ts, (error or "")[:500]),
            )


def run_sync_sequence(
    conn: sqlite3.Connection,
    *,
    config: RuntimeConfig | None = None,
    video_dir: Path | None = None,
    drive_sync_fn: Callable[[], None] | None = None,
    sync_files_fn: Callable[[sqlite3.Connection, Path | None], int] | None = None,
    when_utc_fn: Callable[[], str] | None = None,
    sanitize_errors: bool = True,
    reraise: bool = False,
) -> SyncResult:
    """Executa a sequência Drive -> inventário local -> registro de status de sync."""
    cfg = config or get_runtime_config()
    vdir = video_dir or cfg.video_dir
    ts_fn = when_utc_fn or now_utc
    try:
        if drive_sync_fn is not None:
            drive_sync_fn()
        else:
            sync_drive(cfg)
        if sync_files_fn is not None:
            count = sync_files_fn(conn, vdir)
        else:
            count = sync_files(conn, vdir, config=cfg)
        record_sync_status(conn, True, when_utc=ts_fn())
        return SyncResult(ok=True, count=count)
    except Exception as exc:
        code, msg = classify_error(exc)
        recorded_error = msg if sanitize_errors else str(exc)
        record_sync_status(conn, False, recorded_error, when_utc=ts_fn())
        if reraise:
            raise
        return SyncResult(
            ok=False, error_code=code, error_message=msg, raw_error=str(exc)
        )
